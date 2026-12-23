"""The single canonical write path for amending a submitted or published pipeline request.

Every mid-pipeline and post-publish change flows through here so ``event_requests``,
Logistics' confirmation (``task.deliverable``), ``events``, the booking calendar,
Google Calendar, Design's Notion card, Google Meet, and the teams' tasks stay in sync.
"""

import logging
from datetime import date
from typing import Literal

from sqlalchemy.orm import Session

from app.DB import event_pipeline as queries
from app.DB import pipeline_teams as team_queries
from app.DB.schema import (
    BumpOutcome,
    EventRequests,
    EventRequestRegistration,
    EventRequestStage,
    EventRequestTaskStatus,
    Events,
    EventsLocationType,
    Members,
    PipelineHistoryAction,
    PipelineNotificationKind,
    PipelineTeam,
)
from app.exceptions import DepartmentForbidden, PermissionDenied, PipelineConflict
from app.services import (
    event_deliverables,
    event_pipeline as pipeline,
    event_pipeline_clock as clock,
    pipeline_calendar,
    pipeline_event,
    pipeline_history as history,
    pipeline_kpi,
    pipeline_notifications as notifications,
    pipeline_notion as notion,
)
from app.services.event_follow_ups import FollowUps
from app.services.permissions.catalogue import Perm
from app.services.permissions.dependencies import Caller
from app.services.pipeline_notifications import PendingEmail
from app.services.push import cases as push_cases

logger = logging.getLogger(__name__)

TeamAction = Literal["reopen", "notify", "none"]

# Fields that belong to each permission check when amending a submitted request.
DETAIL_FIELDS = {
    "title",
    "description",
    "event_type",
    "presenter_name",
    "presenter_email",
    "is_official",
    "location_scope",
    "audience",
    "registration",
    "expected_accepted",
    "help_needed",
    "department_action_id",
    "member_action_id",
    "partner_department_ids",
}
SCHEDULE_FIELDS = {"day_modes", "daily_start_time", "daily_end_time"}
DATE_FIELDS = {"start_date", "end_date"}
CONFIRMATION_FIELDS = {"venue", "room", "meet_link", "meet_event_id"}
SETTINGS_FIELDS = {"level", "meeting_url_visibility"}

# Impact rank for merging multiple changed fields per team.
_ACTION_RANK: dict[TeamAction, int] = {"none": 0, "notify": 1, "reopen": 2}


def _higher(a: TeamAction, b: TeamAction) -> TeamAction:
    return a if _ACTION_RANK[a] >= _ACTION_RANK[b] else b


# --------------------------------------------------------------------------- permissions


def can_edit_submitted(caller: Caller, request: EventRequests) -> bool:
    return caller.access.can(Perm.PIPELINE_EDIT_SUBMITTED, request.department_id) or caller.access.can(
        Perm.PIPELINE_EDIT_ANY_REQUEST
    )


def can_redate(caller: Caller, request: EventRequests) -> bool:
    return pipeline.can_redate_held(caller, request)


def can_edit_confirmation(caller: Caller, request: EventRequests) -> bool:
    return caller.access.can(Perm.PIPELINE_EDIT_CONFIRMATION)


def can_reopen_tasks(caller: Caller, request: EventRequests) -> bool:
    return caller.access.can(Perm.PIPELINE_REOPEN_TASKS)


def can_edit_published(caller: Caller, request: EventRequests) -> bool:
    if caller.access.can(Perm.PIPELINE_EDIT_PUBLISHED, request.department_id):
        return True
    return caller.access.can(Perm.PIPELINE_EDIT_PUBLISHED) and caller.access.can(Perm.PIPELINE_EDIT_ANY_REQUEST)


def can_amend(caller: Caller, request: EventRequests) -> bool:
    """Whether the caller can open the unified amendment sheet on this request."""
    if request.stage in (EventRequestStage.DRAFT, EventRequestStage.CANCELLED):
        return False
    if request.stage == EventRequestStage.PUBLISHED:
        return can_edit_published(caller, request)
    return can_edit_submitted(caller, request) or can_redate(caller, request) or can_edit_confirmation(caller, request)


# --------------------------------------------------------------------------- smart impact calculation


def compute_impact(
    request: EventRequests, changes: list[dict], *, actor_is_logistics: bool = False
) -> dict[PipelineTeam, TeamAction]:
    """Default team action (``reopen`` / ``notify`` / ``none``) for each team given ``changes``.

    Tasks still in ``brief`` (not yet reached) always stay ``none``.
    """
    tasks = {t.team: t for t in request.tasks}
    result: dict[PipelineTeam, TeamAction] = {team: "none" for team in pipeline.ALL_TEAMS}
    changed_fields = {c["field"] for c in changes}
    if not changed_fields:
        return result

    def suggest(team: PipelineTeam, when_done: TeamAction, when_open: TeamAction) -> None:
        task = tasks.get(team)
        if task is None or task.status == EventRequestTaskStatus.BRIEF:
            return
        action = when_done if task.status == EventRequestTaskStatus.DONE else when_open
        result[team] = _higher(result[team], action)

    if changed_fields & {"start_date", "end_date", "daily_start_time", "daily_end_time"}:
        suggest(PipelineTeam.DESIGN, "reopen", "notify")
        suggest(PipelineTeam.LOGISTICS, "notify" if actor_is_logistics else "reopen", "notify")
        suggest(PipelineTeam.MEDIA, "reopen", "notify")

    if "day_modes" in changed_fields:
        suggest(PipelineTeam.DESIGN, "reopen", "notify")
        suggest(PipelineTeam.LOGISTICS, "notify" if actor_is_logistics else "reopen", "notify")
        suggest(PipelineTeam.MEDIA, "reopen", "notify")

    if "venue" in changed_fields:
        suggest(PipelineTeam.DESIGN, "reopen", "notify")
        # Updating venue directly in the amendment keeps Logistics confirmed unless dates/mode also moved.
        suggest(PipelineTeam.LOGISTICS, "notify", "notify")
        suggest(PipelineTeam.MEDIA, "notify", "notify")

    if "room" in changed_fields and "venue" not in changed_fields:
        suggest(PipelineTeam.DESIGN, "notify", "notify")
        suggest(PipelineTeam.LOGISTICS, "notify", "notify")
        suggest(PipelineTeam.MEDIA, "notify", "notify")

    if "meet_link" in changed_fields:
        suggest(PipelineTeam.LOGISTICS, "notify", "notify")

    if changed_fields & {"title", "event_type"}:
        suggest(PipelineTeam.DESIGN, "reopen", "notify")
        suggest(PipelineTeam.LOGISTICS, "notify", "notify")
        suggest(PipelineTeam.MEDIA, "reopen", "notify")

    if changed_fields & {"description", "presenter_name"}:
        suggest(PipelineTeam.DESIGN, "notify", "notify")
        suggest(PipelineTeam.LOGISTICS, "notify", "notify")
        suggest(PipelineTeam.MEDIA, "notify", "notify")

    if "registration" in changed_fields:
        suggest(PipelineTeam.DESIGN, "notify", "notify")
        suggest(PipelineTeam.MEDIA, "notify", "notify")

    if "audience" in changed_fields:
        suggest(PipelineTeam.DESIGN, "notify", "notify")
        suggest(PipelineTeam.LOGISTICS, "notify", "notify")

    if "is_official" in changed_fields:
        suggest(PipelineTeam.LOGISTICS, "notify", "notify")

    return result


# --------------------------------------------------------------------------- helpers


def _norm(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in sorted(value.items())} or None
    if hasattr(value, "value"):
        return value.value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _canonical_snapshot(request: EventRequests) -> dict:
    confirmed = pipeline_event.confirmed_event(request)
    logistics = pipeline.get_task(request, PipelineTeam.LOGISTICS)
    raw_deliv = logistics.deliverable if logistics and logistics.deliverable else {}
    start = request.start_date or confirmed.start_date
    end = request.end_date or confirmed.end_date
    day_modes = (
        {k.isoformat() if isinstance(k, date) else str(k): v for k, v in (confirmed.day_modes or {}).items()}
        or dict(request.day_modes or {})
        or None
    )
    return {
        "title": request.title,
        "description": confirmed.description or request.description,
        "event_type": confirmed.event_type or request.event_type,
        "presenter_name": request.presenter_name,
        "presenter_email": request.presenter_email,
        "start_date": start,
        "end_date": end,
        "daily_start_time": confirmed.daily_start_time or request.daily_start_time,
        "daily_end_time": confirmed.daily_end_time or request.daily_end_time,
        "day_modes": day_modes,
        "venue": confirmed.venue,
        "room": confirmed.room,
        "meet_link": raw_deliv.get("meet_link") if "meet_link" in raw_deliv else confirmed.meet_link,
        "meet_event_id": raw_deliv.get("meet_event_id") if "meet_event_id" in raw_deliv else confirmed.meet_event_id,
        "is_official": None if request.is_official is None else bool(request.is_official),
        "location_scope": request.location_scope,
        "audience": request.audience,
        "registration": request.registration,
        "expected_accepted": request.expected_accepted,
        "help_needed": request.help_needed,
        "points_tier": (request.department_action_id, request.member_action_id),
        "partners": sorted(p.department_id for p in request.partners),
    }


def _diff_snapshots(before: dict, after: dict) -> list[dict]:
    out = []
    for key in before:
        old, new = _norm(before[key]), _norm(after[key])
        if old != new:
            out.append({"field": key, "from": old, "to": new})
    return out


def _fill_day_modes(start: date, end: date, provided: dict | None, previous: dict | None) -> dict[str, str]:
    """Ensure every day in ``start``..``end`` has a mode (``on_site`` or ``online``)."""
    days = [d.isoformat() for d in pipeline.days_between(start, end)]
    if provided is not None:
        normalized = {d.isoformat() if isinstance(d, date) else str(d): str(v) for d, v in provided.items()}
        if not set(normalized) <= set(days):
            raise PipelineConflict("mode_outside_dates", "Every day with a mode must be one of the booked days", 422)
        distinct = set(normalized.values())
        fallback = next(iter(distinct)) if len(distinct) == 1 else "on_site"
        return {d: normalized.get(d, fallback) for d in days}
    prev = {str(k): str(v) for k, v in (previous or {}).items()}
    distinct = set(prev.values())
    fallback = next(iter(distinct)) if len(distinct) == 1 else "on_site"
    return {d: prev.get(d, fallback) for d in days}


def _split_location(location: str | None) -> tuple[str | None, str | None]:
    """Split an event's ``venue · room`` location string back into venue and room."""
    if not location or location.strip() in ("-", "Online"):
        return None, None
    parts = [p.strip() for p in location.split("·", 1)]
    if len(parts) == 2:
        return parts[0] or None, parts[1] or None
    return parts[0] or None, None


def _utc_iso(dt) -> str:
    """Serialize naive UTC timestamps with a trailing Z so browsers never parse them as local time."""
    text = dt.isoformat()
    return text if text.endswith("Z") or "+" in text else f"{text}Z"


def _stage_after_reopen(stage: EventRequestStage, reopened: set[PipelineTeam]) -> EventRequestStage:
    """Where a not-yet-published request stands after ``reopened`` teams go back to work.

    Design reopening sends it back to review (Media waits on Design's poster).
    Logistics or Media reopening only takes a ready request back to ``media``,
    the stage in which Logistics and Media may still be working.
    """
    if PipelineTeam.DESIGN in reopened and stage in (EventRequestStage.MEDIA, EventRequestStage.READY):
        return EventRequestStage.IN_REVIEW
    if reopened and stage == EventRequestStage.READY:
        return EventRequestStage.MEDIA
    return stage


# --------------------------------------------------------------------------- amend


def amend(session: Session, caller: Caller, request: EventRequests, fields: dict) -> FollowUps:
    """Amend any subset of a submitted or published request's facts in one atomic step.

    Call inside ``event_pipeline.booking_lock`` whenever ``start_date`` or
    ``end_date`` is present in ``fields``.
    """
    if request.stage in (EventRequestStage.DRAFT, EventRequestStage.CANCELLED):
        raise PipelineConflict(
            "not_amendable", "Drafts are edited directly before submit; cancelled requests cannot be amended"
        )

    reason_raw = fields.pop("reason", None)
    reason = reason_raw.strip() if isinstance(reason_raw, str) else None
    bumps: dict[str, BumpOutcome] = fields.pop("bumps", None) or {}
    requested_actions: dict[PipelineTeam, TeamAction] | None = fields.pop("team_actions", None)
    partners = fields.pop("partner_department_ids", None)

    sent_keys = set(fields.keys())
    if partners is not None:
        sent_keys.add("partner_department_ids")

    is_published = request.stage == EventRequestStage.PUBLISHED
    touches_dates = bool(sent_keys & DATE_FIELDS)
    touches_details = bool(sent_keys & DETAIL_FIELDS)
    touches_schedule = bool(sent_keys & SCHEDULE_FIELDS)
    touches_confirmation = bool(sent_keys & CONFIRMATION_FIELDS)
    touches_settings = bool(sent_keys & SETTINGS_FIELDS)

    # 1. Permission checks per capability
    if is_published:
        if not can_edit_published(caller, request):
            raise PermissionDenied(Perm.PIPELINE_EDIT_PUBLISHED.value)
    else:
        if touches_details and not can_edit_submitted(caller, request):
            raise PermissionDenied(Perm.PIPELINE_EDIT_SUBMITTED.value)
        if touches_dates and not can_redate(caller, request):
            raise PermissionDenied(Perm.PIPELINE_REDATE.value)
        if touches_schedule:
            schedule_keys = sent_keys & SCHEDULE_FIELDS
            day_modes_with_dates = schedule_keys == {"day_modes"} and touches_dates
            if day_modes_with_dates:
                if not (
                    can_redate(caller, request)
                    or can_edit_submitted(caller, request)
                    or can_edit_confirmation(caller, request)
                ):
                    raise PermissionDenied(Perm.PIPELINE_REDATE.value)
            elif not (can_edit_submitted(caller, request) or can_edit_confirmation(caller, request)):
                raise PermissionDenied(Perm.PIPELINE_EDIT_SUBMITTED.value)
        if touches_confirmation:
            logistics = pipeline.get_task(request, PipelineTeam.LOGISTICS)
            logistics_done = logistics is not None and logistics.status == EventRequestTaskStatus.DONE
            if logistics_done and not can_edit_confirmation(caller, request):
                raise PermissionDenied(Perm.PIPELINE_EDIT_CONFIRMATION.value)
            if not logistics_done and not (
                caller.access.can(Perm.PIPELINE_LOGISTICS)
                or can_edit_confirmation(caller, request)
                or can_edit_submitted(caller, request)
            ):
                raise PermissionDenied(Perm.PIPELINE_EDIT_CONFIRMATION.value)
        if touches_settings and not caller.access.can(Perm.PIPELINE_EDIT_EVENT_SETTINGS, request.department_id):
            raise PermissionDenied(Perm.PIPELINE_EDIT_EVENT_SETTINGS.value)
        if not (
            touches_dates
            or touches_details
            or touches_schedule
            or touches_confirmation
            or touches_settings
            or requested_actions
        ):
            if not can_amend(caller, request):
                raise DepartmentForbidden(request.department_id)

    dropped_meet_event_id: str | None = None
    if is_published:
        dropped_meet_event_id = _pull_live_event(session, request)
    before = _canonical_snapshot(request)
    stage_before = request.stage
    now = clock.now()
    live_event = pipeline_event.get_event(session, request) if is_published else None
    live_push_before = push_cases.event_state(live_event) if live_event is not None else None

    # 2. Dates & booking calendar check
    bumped: list[EventRequests] = []
    emails: list[PendingEmail | None] = []
    if touches_dates:
        new_start = fields.get("start_date") or request.start_date
        new_end = fields.get("end_date") or request.end_date
        if new_start is None or new_end is None:
            raise PipelineConflict("bad_range", "Both start_date and end_date are required", 422)
        if (new_start, new_end) != (request.start_date, request.end_date):
            bumped = pipeline.check_bookable(session, caller, new_start, new_end, request.id, bumps)
            request.start_date = new_start
            request.end_date = new_end
            request.undated_reason = None

    # 3. Day modes (always complete across start_date..end_date)
    if request.start_date and request.end_date and (touches_dates or "day_modes" in fields):
        request.day_modes = _fill_day_modes(
            request.start_date, request.end_date, fields.get("day_modes"), request.day_modes
        )

    # 4. Required-field and times validation (never allow clearing required submitted fields to blank/null)
    if "title" in fields:
        clean_title = fields["title"].strip() if isinstance(fields["title"], str) else ""
        if not clean_title:
            raise PipelineConflict("title_required", "Title cannot be empty", 422)
        fields["title"] = clean_title
    if "event_type" in fields and fields["event_type"] is None:
        raise PipelineConflict("event_type_required", "Event type cannot be empty", 422)
    if "daily_start_time" in fields and fields["daily_start_time"] is None:
        raise PipelineConflict("bad_times", "Start time cannot be empty", 422)
    if "daily_end_time" in fields and fields["daily_end_time"] is None:
        raise PipelineConflict("bad_times", "End time cannot be empty", 422)

    new_tstart = fields.get("daily_start_time", request.daily_start_time)
    new_tend = fields.get("daily_end_time", request.daily_end_time)
    if new_tstart and new_tend and new_tend <= new_tstart:
        raise PipelineConflict("bad_times", "End time must be after start time", 422)

    # 5. Request detail columns
    if "department_action_id" in fields or "member_action_id" in fields:
        dep_act = fields.get("department_action_id", request.department_action_id)
        mem_act = fields.get("member_action_id", request.member_action_id)
        if dep_act is None or mem_act is None:
            raise PipelineConflict("points_tier_required", "Both points tier actions are required", 422)
        pipeline.check_points_tier(session, dep_act, mem_act)

    for key in (
        "title",
        "description",
        "event_type",
        "presenter_name",
        "presenter_email",
        "daily_start_time",
        "daily_end_time",
        "location_scope",
        "audience",
        "registration",
        "expected_accepted",
        "help_needed",
        "department_action_id",
        "member_action_id",
    ):
        if key in fields:
            setattr(request, key, fields[key])
    if "is_official" in fields and fields["is_official"] is not None:
        request.is_official = int(bool(fields["is_official"]))
    pipeline.check_official_eligibility(request.is_official, request.location_scope, request.day_modes)

    if partners is not None:
        if request.department_id in partners:
            raise PipelineConflict("self_partner", "A department cannot partner with itself", 422)
        if not set(partners) <= {d.id for d in pipeline.partner_options(session)}:
            raise PipelineConflict("partner_not_this_semester", "A partner must be a department of this semester", 422)
        queries.set_partners(session, request, partners)

    # 6. Keep Logistics' brief and deliverable canonically synced
    logistics = pipeline.get_task(request, PipelineTeam.LOGISTICS)
    if logistics is not None:
        if touches_confirmation and logistics.brief is not None:
            brief = dict(logistics.brief)
            if "venue" in fields:
                brief["venue"] = fields["venue"]
            if "room" in fields:
                brief["room"] = fields["room"]
            logistics.brief = brief

        needs_deliv_update = logistics.deliverable is not None or touches_confirmation
        if needs_deliv_update:
            conf = event_deliverables.logistics_confirmation(request, logistics)
            assert conf is not None
            prev_meet_link = conf.meet_link
            prev_meet_event_id = conf.meet_event_id
            if request.start_date:
                conf.start_date = request.start_date
            if request.end_date:
                conf.end_date = request.end_date
            if request.day_modes:
                conf.day_modes = {date.fromisoformat(k): v for k, v in request.day_modes.items()}
            if "daily_start_time" in fields:
                conf.daily_start_time = fields["daily_start_time"]
            if "daily_end_time" in fields:
                conf.daily_end_time = fields["daily_end_time"]
            if "event_type" in fields:
                conf.event_type = fields["event_type"]
            if "description" in fields:
                conf.description = fields["description"]
            if "venue" in fields:
                conf.venue = fields["venue"]
            if "room" in fields:
                conf.room = fields["room"]
            if "meet_link" in fields:
                link = fields["meet_link"].strip() if isinstance(fields["meet_link"], str) else None
                if link and not event_deliverables.is_web_link(link):
                    raise PipelineConflict("invalid_meet_link", "Meeting link must start with http:// or https://", 422)
                conf.meet_link = link or None
                if prev_meet_event_id and conf.meet_link != prev_meet_link and "meet_event_id" not in fields:
                    dropped_meet_event_id = prev_meet_event_id
                    conf.meet_event_id = None
            if "meet_event_id" in fields:
                conf.meet_event_id = fields["meet_event_id"]
            # Clear meet_link/meet_event_id if no day is online; clear venue/room if no day is on_site.
            modes_set = set((conf.day_modes or {}).values())
            if modes_set and "online" not in modes_set:
                conf.meet_link = None
                if conf.meet_event_id:
                    dropped_meet_event_id = conf.meet_event_id
                    conf.meet_event_id = None
            if modes_set and "on_site" not in modes_set:
                conf.venue = None
                conf.room = None
            logistics.deliverable = conf.model_dump(mode="json")
            logistics.deliverable_version = event_deliverables.DELIVERABLE_VERSION

    # 7. Event-only settings if included (works both pre-publish and post-publish)
    settings_changes = {}
    if touches_settings:
        settings_payload = {k: fields[k] for k in SETTINGS_FIELDS if k in fields}
        takes_reg = (
            request.registration is not None and request.registration != EventRequestRegistration.NONE
            if "registration" in fields
            else None
        )
        settings_changes = pipeline_event.save_settings(
            session,
            caller.member,
            request,
            settings_payload,
            allow_published=is_published,
            takes_registrations=takes_reg,
        )

    # 8. Compute diff
    after = _canonical_snapshot(request)
    changes = _diff_snapshots(before, after)

    asked_for_action = bool(requested_actions) and any(a != "none" for a in requested_actions.values())
    if not changes and not settings_changes and not asked_for_action:
        return FollowUps()

    # 9. Smart impact defaults + optional caller overrides
    actor_is_logistics = caller.access.holds(Perm.PIPELINE_LOGISTICS)
    defaults = compute_impact(request, changes, actor_is_logistics=actor_is_logistics)
    final_actions = dict(defaults)
    if requested_actions is not None:
        differs_from_default = any(requested_actions.get(t, defaults[t]) != defaults[t] for t in pipeline.ALL_TEAMS)
        if differs_from_default and not can_reopen_tasks(caller, request):
            raise PermissionDenied(Perm.PIPELINE_REOPEN_TASKS.value)
        for team, act in requested_actions.items():
            task = pipeline.get_task(request, team)
            if task is not None and task.status != EventRequestTaskStatus.BRIEF:
                if act == "reopen" and request.stage == EventRequestStage.RETURNED:
                    raise PipelineConflict(
                        "cannot_reopen", "Cannot reopen a team while the request is returned to its department"
                    )
                final_actions[team] = act

    needs_reason = bool(changes or any(a == "reopen" for a in final_actions.values()))
    if needs_reason and not reason:
        raise PipelineConflict("reason_required", "Say why this request is changing so the teams know", 422)

    # 9b. Switching online/on-site (or editing venue/Meet link) on a live event or without reopening Logistics
    # must leave the mode's required place or link populated.
    logistics_stays_confirmed = is_published or (
        logistics is not None
        and logistics.status == EventRequestTaskStatus.DONE
        and final_actions[PipelineTeam.LOGISTICS] != "reopen"
    )
    if logistics_stays_confirmed and ("day_modes" in fields or "venue" in fields or "meet_link" in fields):
        modes_set = set((request.day_modes or {}).values())
        conf_now = event_deliverables.logistics_confirmation(request, logistics) if logistics is not None else None
        if ("day_modes" in fields or "venue" in fields) and "on_site" in modes_set:
            venue_now = conf_now.venue if conf_now is not None else None
            if not (venue_now and venue_now.strip()):
                raise PipelineConflict("venue_required", "An on-site event needs a venue", 422)
        if ("day_modes" in fields or "meet_link" in fields) and "online" in modes_set:
            link_now = conf_now.meet_link if conf_now is not None else None
            if not (link_now and event_deliverables.is_web_link(link_now)):
                raise PipelineConflict("meet_link_required", "An online event needs a valid Meet link", 422)

    # 10. Apply team reopens and notifications (never wipes deliverables!)
    reopened_teams: list[str] = []
    notified_teams: list[str] = []
    change_summary = {
        "at": _utc_iso(now),
        "actor": {"member_id": caller.member.id, "name": caller.member.name},
        "reason": reason or "",
        "changes": changes,
    }
    teams_map = team_queries.get_teams(session)

    for team in pipeline.ALL_TEAMS:
        act = final_actions[team]
        task = pipeline.get_task(request, team)
        if act == "none" or task is None or task.status == EventRequestTaskStatus.BRIEF:
            continue
        dept = teams_map.get(team)
        if act == "reopen":
            task.status = EventRequestTaskStatus.OPEN
            task.opened_at = now
            task.done_at = None
            task.done_by = None
            task.reopened_at = now
            task.last_change = {**change_summary, "action": "reopen"}
            reopened_teams.append(team.value)
            if dept is not None:
                notifications.notify(
                    session,
                    dept.id,
                    request,
                    PipelineNotificationKind.TASK_REOPENED,
                    {"team": team.value, "changes": changes, "reason": reason},
                )
                emails.append(
                    notifications.department_email(
                        session,
                        dept.id,
                        request,
                        PipelineNotificationKind.TASK_REOPENED,
                        caller.member,
                        changes=changes,
                        reason=reason,
                    )
                )
        elif act == "notify":
            task.last_change = {**change_summary, "action": "notify"}
            notified_teams.append(team.value)
            if dept is not None:
                notifications.notify(
                    session,
                    dept.id,
                    request,
                    PipelineNotificationKind.REQUEST_AMENDED,
                    {"team": team.value, "changes": changes, "reason": reason},
                )
                emails.append(
                    notifications.department_email(
                        session,
                        dept.id,
                        request,
                        PipelineNotificationKind.REQUEST_AMENDED,
                        caller.member,
                        changes=changes,
                        reason=reason,
                    )
                )

    # 11. Stage update (published NEVER unpublishes!)
    if not is_published:
        request.stage = _stage_after_reopen(request.stage, {PipelineTeam(t) for t in reopened_teams})

    # 12. Notify requesting department if an external editor/admin changed their request
    if changes and not caller.access.holds(Perm.PIPELINE_REQUEST, request.department_id):
        notifications.notify(
            session,
            request.department_id,
            request,
            PipelineNotificationKind.REQUEST_AMENDED,
            {"changes": changes, "reason": reason, "reopened": reopened_teams},
        )
        emails.append(
            notifications.department_email(
                session,
                request.department_id,
                request,
                PipelineNotificationKind.REQUEST_AMENDED,
                caller.member,
                changes=changes,
                reason=reason,
            )
        )

    # 13. Apply bumps on overlapping requests
    for other in bumped:
        emails.append(pipeline.bump(session, caller, other, bumps[other.id], request))

    # 14. Sync event (draft or published) + record immutable non-collapsed history + Notion + Calendar
    push_kicked = False
    if is_published:
        parts = pipeline_event.parts_for(c["field"] for c in changes)
        if parts:
            push_kicked = pipeline_event.sync_published(
                session, request, caller.member, parts, push_before=live_push_before
            )
        elif "meeting_url_visibility" in settings_changes and live_event is not None and live_push_before is not None:
            push_kicked = push_cases.event_changed(session, live_event, live_push_before, None) > 0
    else:
        pipeline_event.sync(session, request)

    history_details: dict = {
        "changes": changes,
        "reason": reason,
        "reopened": reopened_teams,
        "notified": notified_teams,
        "stage_before": stage_before.value,
        "stage_after": request.stage.value,
    }
    if settings_changes:
        history_details["event"] = settings_changes
    history.record(session, PipelineHistoryAction.AMENDED, caller.member, request, history_details)
    notion.mark(session, request, reopened=("design" in reopened_teams))
    pipeline_calendar.mark(session, request)

    # 15. Prepare Google Meet calendar & presenter co-host sync if needed
    meet_sync = None
    meet_room_sync = None
    if logistics is not None and logistics.deliverable and logistics.deliverable.get("meet_event_id"):
        if any(
            c["field"] in {"start_date", "end_date", "daily_start_time", "daily_end_time", "title", "description"}
            for c in changes
        ):
            meet_title, meet_desc = pipeline.meet_title(request, logistics)
            meet_sync = (request.id, dict(logistics.deliverable), meet_title, meet_desc)
        if any(c["field"] == "presenter_email" for c in changes) and logistics.deliverable.get("meet_link"):
            meet_room_sync = (request.id, logistics.deliverable.get("meet_link"), request.presenter_email)

    session.flush()
    logger.info(
        "Request %s amended by member %s: fields=%s reopened=%s notified=%s",
        request.id,
        caller.member.id,
        [c["field"] for c in changes],
        reopened_teams,
        notified_teams,
    )
    # Department points count the event's days, so either end of the range moves them.
    points_cache_refresh = is_published and any(
        c["field"] in {"points_tier", "start_date", "end_date"} for c in changes
    )
    return FollowUps(
        emails=emails,
        notion=[*bumped, request],
        calendar=[*(r.id for r in bumped), request.id],
        meet_sync=[meet_sync] if meet_sync is not None else [],
        meet_room_sync=[meet_room_sync] if meet_room_sync is not None else [],
        drop_meet=[dropped_meet_event_id] if dropped_meet_event_id else [],
        push=push_kicked,
        reset_cache=is_published,
        refresh_points_cache=points_cache_refresh,
    )


# --------------------------------------------------------------------------- standalone task reopen


def reopen_task(session: Session, caller: Caller, request: EventRequests, team: PipelineTeam, reason: str) -> FollowUps:
    """Reopen a finished team's task directly, keeping its deliverable intact."""
    if not can_reopen_tasks(caller, request):
        raise PermissionDenied(Perm.PIPELINE_REOPEN_TASKS.value)
    if request.stage in (EventRequestStage.DRAFT, EventRequestStage.RETURNED, EventRequestStage.CANCELLED):
        raise PipelineConflict("cannot_reopen", f"Cannot reopen a task on a {request.stage.value} request")
    reason = reason.strip()
    if not reason:
        raise PipelineConflict("reason_required", "Say why this task is being reopened", 422)
    task = pipeline.get_task(request, team)
    if task is None or task.status != EventRequestTaskStatus.DONE:
        raise PipelineConflict("not_done", f"The {team.value} part is not finished")

    now = clock.now()
    task.status = EventRequestTaskStatus.OPEN
    task.opened_at = now
    task.done_at = None
    task.done_by = None
    task.reopened_at = now
    task.last_change = {
        "at": _utc_iso(now),
        "actor": {"member_id": caller.member.id, "name": caller.member.name},
        "reason": reason,
        "changes": [],
        "action": "reopen",
    }
    if request.stage != EventRequestStage.PUBLISHED:
        request.stage = _stage_after_reopen(request.stage, {team})
    else:
        _pull_live_event(session, request)

    history.record(
        session, PipelineHistoryAction.TASK_REOPENED, caller.member, request, {"team": team.value, "reason": reason}
    )
    emails: list[PendingEmail | None] = []
    dept = team_queries.get_teams(session).get(team)
    if dept is not None:
        notifications.notify(
            session, dept.id, request, PipelineNotificationKind.TASK_REOPENED, {"team": team.value, "reason": reason}
        )
        emails.append(
            notifications.department_email(
                session, dept.id, request, PipelineNotificationKind.TASK_REOPENED, caller.member, note=reason
            )
        )
    notion.mark(session, request, reopened=(team == PipelineTeam.DESIGN))
    pipeline_calendar.mark(session, request)
    session.flush()
    logger.info("Request %s: %s task reopened by member %s", request.id, team.value, caller.member.id)
    return FollowUps(emails=emails, notion=[request], calendar=[request.id])


# --------------------------------------------------------------------------- sync back from /events edits


def _pull_from_event(request: EventRequests, event: Events) -> tuple[bool, str | None]:
    """Copy a published event's facts back onto its request, Logistics' confirmation and Design's poster.

    Returns ``(poster_changed, dropped_meet_event_id)``.
    """
    dates = [day.starts_at.date() for day in event.days]
    new_start, new_end = dates[0], dates[-1]
    new_mode = "online" if event.location_type == EventsLocationType.ONLINE else "on_site"

    request.title = event.name
    request.description = event.description
    request.start_date = new_start
    request.end_date = new_end
    request.daily_start_time = event.start_datetime.time()
    request.daily_end_time = event.end_datetime.time()
    request.is_official = int(bool(event.is_official))

    # Preserve existing day modes on overlapping days for hybrid events when staying on-site.
    prev_modes = dict(request.day_modes or {})
    # The request books every date from its start to its end, so the dates between separate days need a mode too.
    held = {d.isoformat() for d in dates}
    new_days = [d.isoformat() for d in pipeline.days_between(new_start, new_end)]
    if new_mode == "online":
        request.day_modes = {d: "online" for d in new_days}
    else:
        rebuilt = {d: prev_modes.get(d, "on_site") if d in held else "on_site" for d in new_days}
        if "on_site" not in {rebuilt[d] for d in held}:
            rebuilt = {d: "on_site" for d in new_days}
        request.day_modes = rebuilt

    venue, room = _split_location(event.location)
    dropped_meet_event_id: str | None = None
    logistics = pipeline.get_task(request, PipelineTeam.LOGISTICS)
    if logistics is not None:
        if logistics.deliverable is not None:
            conf = event_deliverables.LogisticsDeliverableV1.model_validate(logistics.deliverable)
            prev_meet_link = conf.meet_link
            prev_meet_event_id = conf.meet_event_id
            conf.start_date = new_start
            conf.end_date = new_end
            conf.daily_start_time = request.daily_start_time
            conf.daily_end_time = request.daily_end_time
            conf.day_modes = {date.fromisoformat(k): v for k, v in (request.day_modes or {}).items()}
            conf.description = event.description
            if new_mode == "online":
                conf.venue = None
                conf.room = None
                conf.meet_link = event.meeting_url
            else:
                conf.venue = venue
                conf.room = room
                conf.meet_link = event.meeting_url if "online" in (request.day_modes or {}).values() else None
            if prev_meet_event_id and conf.meet_link != prev_meet_link:
                dropped_meet_event_id = prev_meet_event_id
                conf.meet_event_id = None
            logistics.deliverable = conf.model_dump(mode="json")
        elif logistics.brief is not None and new_mode != "online":
            brief = dict(logistics.brief)
            brief["venue"] = venue
            brief["room"] = room
            logistics.brief = brief

    design = pipeline.get_task(request, PipelineTeam.DESIGN)
    poster_changed = False
    if design is not None and event.image_url:
        old_poster = (design.deliverable or {}).get("poster_url")
        if old_poster != event.image_url:
            design.deliverable = {"poster_url": event.image_url}
            design.deliverable_version = event_deliverables.DELIVERABLE_VERSION
            poster_changed = True

    return poster_changed, dropped_meet_event_id


def _pull_live_event(session: Session, request: EventRequests) -> str | None:
    """Before a published request changes, take what members see as its starting point.

    Edits made on the Events page before the two-way sync existed never reached
    the request, so it may hold its publish-time facts. Pulling the live event
    first means an amendment changes only what it names.
    """
    event = pipeline_event.get_event(session, request)
    if event is not None:
        _, dropped_meet_event_id = _pull_from_event(request, event)
        return dropped_meet_event_id
    return None


def sync_from_event_edit(
    session: Session,
    actor: Members,
    event: Events,
    *,
    department_action_id: int | None = None,
    member_action_id: int | None = None,
) -> FollowUps:
    """Mirror a post-publish edit made on ``/events/{id}`` back onto its pipeline request.

    Updates ``event_requests`` dates/title/description/day_modes, Logistics'
    confirmation/brief, and Design's poster so the booking calendar immediately
    frees old days and reserves the new ones, updates Design's Notion card,
    writes ``EVENT_SYNCED_BACK`` to ``pipeline_history``, sets ``last_change``
    on affected teams, and notifies them when facts changed.
    """
    request = queries.get_request_for_event(session, event.id)
    if request is None:
        return FollowUps()
    if request.stage != EventRequestStage.PUBLISHED:
        calendar_id = pipeline_calendar.mark_event(session, event.id)
        return FollowUps(calendar=[calendar_id] if calendar_id else [])

    before = _canonical_snapshot(request)
    if department_action_id is not None:
        request.department_action_id = department_action_id
    if member_action_id is not None:
        request.member_action_id = member_action_id
    poster_changed, dropped_meet_event_id = _pull_from_event(request, event)
    logistics = pipeline.get_task(request, PipelineTeam.LOGISTICS)

    after = _canonical_snapshot(request)
    changes = _diff_snapshots(before, after)
    if not changes and not poster_changed and not dropped_meet_event_id:
        calendar_id = pipeline_calendar.mark_event(session, event.id)
        return FollowUps(calendar=[calendar_id] if calendar_id else [])

    history.record(
        session, PipelineHistoryAction.EVENT_SYNCED_BACK, actor, request, {"event_id": event.id, "changes": changes}
    )
    notion.mark(session, request)
    pipeline_calendar.mark(session, request)

    # Notify teams whose work depends on the changed fields (without unpublishing).
    now = clock.now()
    impact = compute_impact(request, changes)
    teams_map = team_queries.get_teams(session)
    emails: list[PendingEmail | None] = []
    change_summary = {
        "at": _utc_iso(now),
        "actor": {"member_id": actor.id, "name": actor.name},
        "reason": "",
        "changes": changes,
        "action": "notify",
    }
    for team, action in impact.items():
        if action == "none":
            continue
        task = pipeline.get_task(request, team)
        if task is not None and task.status != EventRequestTaskStatus.BRIEF:
            task.last_change = dict(change_summary)
        dept = teams_map.get(team)
        if dept is None:
            continue
        notifications.notify(
            session,
            dept.id,
            request,
            PipelineNotificationKind.REQUEST_AMENDED,
            {"team": team.value, "changes": changes, "from_events_page": True},
        )
        emails.append(
            notifications.department_email(
                session, dept.id, request, PipelineNotificationKind.REQUEST_AMENDED, actor, changes=changes
            )
        )

    meet_sync = None
    if (
        logistics is not None
        and logistics.deliverable
        and logistics.deliverable.get("meet_event_id")
        and any(
            c["field"] in {"start_date", "end_date", "daily_start_time", "daily_end_time", "title", "description"}
            for c in changes
        )
    ):
        meet_title, meet_desc = pipeline.meet_title(request, logistics)
        meet_sync = (request.id, dict(logistics.deliverable), meet_title, meet_desc)

    session.flush()
    logger.info(
        "Event %s edit synced back to published request %s: fields=%s",
        event.id,
        request.id,
        [c["field"] for c in changes],
    )
    return FollowUps(
        emails=emails,
        notion=[request],
        calendar=[request.id],
        meet_sync=[meet_sync] if meet_sync is not None else [],
        drop_meet=[dropped_meet_event_id] if dropped_meet_event_id else [],
    )


def sync_from_event_cancelled(session: Session, actor: Members, event: Events) -> FollowUps:
    """When a published pipeline event is cancelled from /events, cancel its request so the calendar frees its days."""
    request = queries.get_request_for_event(session, event.id)
    if request is None or request.stage != EventRequestStage.PUBLISHED:
        return FollowUps()
    request.stage = EventRequestStage.CANCELLED
    request.cancelled_at = clock.now()
    request.cancelled_by = actor.id
    history.record(
        session,
        PipelineHistoryAction.CANCELLED,
        actor,
        request,
        {
            "stage": EventRequestStage.PUBLISHED.value,
            "event_id": event.id,
            "dates": [
                request.start_date.isoformat() if request.start_date else None,
                request.end_date.isoformat() if request.end_date else None,
            ],
        },
    )
    notion.mark(session, request)
    pipeline_calendar.mark(session, request)
    session.flush()
    return FollowUps(notion=[request], calendar=[request.id])


def sync_from_event_restored(session: Session, actor: Members, event: Events) -> FollowUps:
    """When a cancelled pipeline event is un-cancelled on /events, restore its request to published."""
    request = queries.get_request_for_event(session, event.id)
    if request is None or request.stage != EventRequestStage.CANCELLED:
        return FollowUps()
    request.stage = EventRequestStage.PUBLISHED
    request.cancelled_at = None
    request.cancelled_by = None
    _, dropped_meet_event_id = _pull_from_event(request, event)
    history.record(
        session,
        PipelineHistoryAction.EVENT_SYNCED_BACK,
        actor,
        request,
        {"event_id": event.id, "restored": True, "stage": ["cancelled", "published"]},
    )
    notion.mark(session, request)
    pipeline_calendar.mark(session, request)
    pipeline_kpi.sync_if_published(session, request, actor)
    session.flush()
    logger.info("Event %s un-cancelled; pipeline request %s restored to published", event.id, request.id)
    return FollowUps(
        notion=[request], calendar=[request.id], drop_meet=[dropped_meet_event_id] if dropped_meet_event_id else []
    )


def sync_from_event_deleted(session: Session, actor: Members, event: Events) -> FollowUps:
    """Record deletion on the publishing pipeline request and mark its calendar entry for removal."""
    calendar_request = pipeline_calendar.mark_event(session, event.id)
    request = queries.get_request_for_event(session, event.id)
    if request is not None:
        history.record(
            session,
            PipelineHistoryAction.EVENT_DELETED,
            actor,
            request,
            {"event_id": event.id, "event_name": event.name},
        )
    return FollowUps(calendar=[calendar_request] if calendar_request else [])

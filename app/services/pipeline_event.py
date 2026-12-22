"""The event a pipeline request becomes: a draft from submit, the same event once published.

A request gets its event the moment it is submitted: a ``draft`` row in
``events``, linked by ``event_requests.event_id``. Nobody types into it. Until
the request is published, every field the pipeline owns is copied onto it
(``sync``) after each change: the name, points tier and registration from the
request's details; the dates, times, place, description and Meet link as the
department asked for them, then as Logistics confirmed them once it is done;
the image from Design's poster. Only the event's own settings (its level, who
sees the meeting link) are set on it directly, from the pipeline
(``save_settings``), by whoever acts for the requesting department.

Publishing flips that same event to ``published``, opening registration with it
or not: the department decides at the publish button, as on the Events page. Cancelling the request
deletes the draft: it was never public and never took a registration. While a
request holds its event, the Events page shows it read-only (``refuse_if_held``)
so nothing is edited in two places. After publish both pages edit the event:
an amendment from the pipeline writes only the parts it changed
(``sync_published``), and an Events page edit is copied back onto the request
(``pipeline_amendment.sync_from_event_edit``).

A draft is invisible outside the admin: points, the leaderboard and the public
lists count published events only, and the website and the app hide drafts.
See docs/plans/gdg-56-pipeline-event-bridge.md.
"""

import logging
from datetime import datetime, time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.DB import event_pipeline as queries
from app.DB import events as events_queries
from app.DB import logs as log_queries
from app.DB.schema import (
    EventHistoryAction,
    EventRequests,
    EventRequestStage,
    EventRequestTaskStatus,
    Events,
    EventsLevel,
    EventsLocationType,
    EventsMeetingUrlVisibility,
    EventsStatus,
    FormRegistrationStatus,
    Forms,
    FormType,
    Members,
    PipelineTeam,
)
from app.exceptions import PipelineConflict
from app.routers.models import Events_model, createEvent_model
from app.semesters import semester_for_event
from app.services import event_deliverables, event_history, event_lifecycle
from app.services.events import create_full_event
from app.services.push import cases as push_cases

logger = logging.getLogger(__name__)

# The pipeline writes the event in these stages; from publish on, the Events page does.
HOLDING_STAGES = {
    EventRequestStage.DRAFT,
    EventRequestStage.IN_REVIEW,
    EventRequestStage.RETURNED,
    EventRequestStage.MEDIA,
    EventRequestStage.READY,
}

# The event's settings the pipeline lets the department set, and only these.
SETTINGS = ("level", "meeting_url_visibility")


def _task(request: EventRequests, team: PipelineTeam):
    return next((task for task in request.tasks if task.team == team), None)


def confirmed_event(request: EventRequests) -> event_deliverables.LogisticsDeliverableV1:
    """When, where and what: as the department asked, or as Logistics confirmed (or an amendment set).

    Logistics' saved but unconfirmed first draft never reaches the event; once
    confirmed (or amended after confirmation), the saved confirmation wins even
    while Logistics is reopened to re-verify it.
    """
    task = _task(request, PipelineTeam.LOGISTICS)
    if (
        task is not None
        and task.deliverable is not None
        and (task.status == EventRequestTaskStatus.DONE or task.reopened_at is not None)
    ):
        return event_deliverables.LogisticsDeliverableV1.model_validate(task.deliverable)
    return event_deliverables.logistics_prefill(request, task.brief if task else None)


def event_for(request: EventRequests, status: str = "draft") -> createEvent_model:
    """The event the request is right now, as ``POST /events/`` would take it.

    Times are wall-clock Riyadh times, the way the event form stores them. A mix
    of on-site and online days is on-site at the venue, with the Meet link for
    the online days. A request without dates (it lost them) keeps whatever the
    event already has; ``sync`` handles that.
    """
    confirmed = confirmed_event(request)
    modes = set((confirmed.day_modes or {}).values())
    on_site = "on_site" in modes or not modes
    place = " · ".join(p.strip() for p in (confirmed.venue, confirmed.room) if p and p.strip())
    design = _task(request, PipelineTeam.DESIGN)
    poster = (design.deliverable or {}).get("poster_url") if design else None
    # The request's dates: Logistics confirming other days moves them too, and a
    # re-date after the confirmation moves them where the confirmation can't.
    start_date = request.start_date or confirmed.start_date
    end_date = request.end_date or confirmed.end_date
    registration = request.registration.value if request.registration else "none"
    return createEvent_model(
        event=Events_model(
            name=request.title or f"Event request {request.id}",
            description=confirmed.description or request.description,
            location_type=EventsLocationType.ON_SITE if on_site else EventsLocationType.ONLINE,
            location=(place or "-")[:100] if on_site else "Online",
            start_datetime=datetime.combine(start_date, confirmed.daily_start_time or time(0, 0)),  # type: ignore[arg-type]
            end_datetime=datetime.combine(end_date, confirmed.daily_end_time or time(23, 59)),  # type: ignore[arg-type]
            status=status,  # type: ignore[arg-type]
            image_url=poster,
            meeting_url=confirmed.meet_link if "online" in modes else None,
            is_official=int(bool(request.is_official)),
        ),
        form_type="none" if registration == "none" else "registration",
        # A draft takes no registrations; publish opens them, or not (``publish``).
        registration_status="not_open",
        department_action_id=request.department_action_id,  # type: ignore[arg-type]
        member_action_id=request.member_action_id,  # type: ignore[arg-type]
        department_id=request.department_id,
    )


def get_event(session: Session, request: EventRequests) -> Events | None:
    return session.get(Events, request.event_id) if request.event_id else None


def holds(request: EventRequests) -> bool:
    """Whether the pipeline still writes this request's event."""
    return request.event_id is not None and request.stage in HOLDING_STAGES


def can_build(request: EventRequests) -> bool:
    """Whether the request has what an event needs: dates and a points tier. True from submit on."""
    return (
        request.start_date is not None
        and request.end_date is not None
        and request.department_action_id is not None
        and request.member_action_id is not None
    )


def ensure(session: Session, request: EventRequests, actor: Members | None) -> Events:
    """The request's draft event, made from the request now if it has none yet.

    Called at submit, at publish (a request submitted before this existed), and
    by the sweep's backfill. ``actor`` is who made it happen; the sweep has none,
    and then the submitter stands in.
    """
    event = get_event(session, request)
    if event is not None:
        return event
    if not can_build(request):
        raise PipelineConflict("no_event_yet", "The request needs its dates and points tier before it has an event")
    created_by = actor.id if actor else (request.submitted_by or request.requested_by)
    event, _department_log = create_full_event(
        session, event_for(request), responsible_member_id=request.requested_by, created_by=created_by
    )
    request.event_id = event.id
    event_history.record(
        session,
        event,
        EventHistoryAction.CREATED,
        actor,
        {"pipeline_request_id": request.id, "department_id": request.department_id},
    )
    session.flush()
    logger.info("Request %s has its draft event %s", request.id, event.id)
    return event


# The parts of an event the pipeline projects. A draft gets all of them on every
# change; a published event gets only the parts a change touched, so whatever was
# edited on the Events page and is not part of the change stays as it is.
PARTS = frozenset({"name", "description", "when", "place", "meeting_url", "image", "is_official", "points", "form"})

# Which parts each amended request field (``pipeline_amendment``'s diff keys) writes.
FIELD_PARTS: dict[str, frozenset[str]] = {
    "title": frozenset({"name"}),
    "description": frozenset({"description"}),
    "start_date": frozenset({"when"}),
    "end_date": frozenset({"when"}),
    "daily_start_time": frozenset({"when"}),
    "daily_end_time": frozenset({"when"}),
    "day_modes": frozenset({"place", "meeting_url"}),
    "venue": frozenset({"place"}),
    "room": frozenset({"place"}),
    "meet_link": frozenset({"meeting_url"}),
    "is_official": frozenset({"is_official"}),
    "points_tier": frozenset({"points"}),
    "registration": frozenset({"form"}),
}

# What a Logistics confirmation carries, for a post-publish revision Logistics finishes.
CONFIRMATION_PARTS = frozenset({"description", "when", "place", "meeting_url"})


def parts_for(fields) -> set[str]:
    """The event parts the given changed request fields write."""
    return set().union(*(FIELD_PARTS.get(field, frozenset()) for field in fields))


def _apply_projected_fields(
    session: Session, event: Events, data: createEvent_model, parts: frozenset[str] | set[str] = PARTS
) -> None:
    from sqlalchemy import update

    from app.DB.bonuses import follow_event_bonuses
    from app.DB.schema import Bonuses

    fields = data.event
    bonus_updates: dict[str, object] = {}
    if "when" in parts:
        if fields.end_datetime.date() != event.end_datetime.date():
            new_sem_id = semester_for_event(session, fields.end_datetime, None).id
            if new_sem_id != event.semester_id:
                event.semester_id = new_sem_id
                bonus_updates["semester_id"] = new_sem_id
    if bonus_updates:
        session.execute(update(Bonuses).where(Bonuses.event_id == event.id).values(**bonus_updates))
    follow_event_bonuses(
        session,
        event.id,
        event.name,
        fields.name if "name" in parts else event.name,
        event.start_datetime,
        fields.start_datetime if "when" in parts else event.start_datetime,
    )
    if "name" in parts:
        event.name = fields.name
    if "description" in parts:
        event.description = fields.description
    if "place" in parts:
        event.location_type = EventsLocationType(fields.location_type)
        event.location = fields.location
    if "when" in parts:
        event.start_datetime = fields.start_datetime
        event.end_datetime = fields.end_datetime
    if "image" in parts:
        event.image_url = fields.image_url
    if "meeting_url" in parts:
        event.meeting_url = fields.meeting_url
    if "is_official" in parts:
        event.is_official = fields.is_official
    if "points" in parts or "when" in parts:
        _sync_points(session, event, data, tier="points" in parts)
    if "form" in parts:
        _sync_form(session, event, FormType(data.form_type))


def sync(session: Session, request: EventRequests) -> None:
    """Copy what the pipeline owns onto the request's draft event. Does nothing once it is published."""
    if not holds(request):
        return
    event = get_event(session, request)
    if event is None or event.status != EventsStatus.DRAFT:
        return
    data = event_for(request) if can_build(request) else None
    if data is None:
        # It lost its dates (or the tier, back as a draft): keep the last good copy, update the rest.
        event.name = request.title or event.name
        event.is_official = int(bool(request.is_official))
        session.flush()
        return
    _apply_projected_fields(session, event, data)
    session.flush()


def sync_published(
    session: Session, request: EventRequests, actor: Members | None, parts: set[str], *, push_before: dict | None = None
) -> bool:
    """Sync the ``parts`` an amendment changed onto the published event, without unpublishing it.

    Only those parts are written: the rest of the live event belongs to the
    Events page. Records ``EventHistoryAction.EDITED`` and queues registrant
    push notifications when watched fields changed. Returns True when push
    delivery should be kicked.
    """
    if request.stage != EventRequestStage.PUBLISHED or request.event_id is None or not parts:
        return False
    event = session.scalar(select(Events).where(Events.id == request.event_id).with_for_update())
    if event is None or not can_build(request):
        return False
    watched_fields = (*event_history.EDITED_FIELDS, "meeting_url")
    before = event_history.snapshot(event, fields=watched_fields)
    push_state_before = push_before if push_before is not None else push_cases.event_state(event)
    data = event_for(request, status=event.status.value)
    _apply_projected_fields(session, event, data, parts)
    session.flush()
    changed = event_history.changes(before, event_history.snapshot(event, fields=watched_fields))
    recorded = event_history.record(session, event, EventHistoryAction.EDITED, actor, changed) if changed else None
    pushed = push_cases.event_changed(session, event, push_state_before, recorded.id if recorded else None)
    session.flush()
    return pushed > 0


def sync_poster_to_published(session: Session, request: EventRequests, actor: Members | None, url: str) -> None:
    """Update a published event's poster immediately when Design replaces it after publish."""
    if request.stage != EventRequestStage.PUBLISHED or request.event_id is None:
        return
    event = session.scalar(select(Events).where(Events.id == request.event_id).with_for_update())
    if event is None:
        return
    old = event.image_url
    if old == url:
        return
    event.image_url = url
    event_history.record(session, event, EventHistoryAction.EDITED, actor, {"image_url": [old, url]})
    session.flush()


def _sync_points(session: Session, event: Events, data: createEvent_model, tier: bool = True) -> None:
    """The points tier on the two logs (unless ``tier`` is false), and a department log row per day,
    as ``PUT /events/{id}`` keeps them."""
    department_log = member_log = None
    for log in log_queries.get_logs_by_event_id(session, event.id):
        if log_queries.get_department_id_from_log(session, log.id) is not None:
            department_log = log
        else:
            member_log = log
    if department_log is None or member_log is None:
        logger.warning("Draft event %s is missing its logs; its points tier was not updated", event.id)
        return
    if tier and department_log.action_id != data.department_action_id:
        log_queries.update_log_action_id(session, department_log.id, data.department_action_id)
    if tier and member_log.action_id != data.member_action_id:
        log_queries.update_log_action_id(session, member_log.id, data.member_action_id)
    # Counted by date, never below one: an end time before the start time must not drop the only day.
    days = max((event.end_datetime.date() - event.start_datetime.date()).days + 1, 1)
    have = log_queries.get_department_logs_count(session, department_log.id)
    if days > have:
        for _ in range(days - have):
            log_queries.create_department_log(session, data.department_id, department_log.id)
    elif days < have:
        log_queries.delete_n_department_logs(session, department_log.id, have - days)


def _form(session: Session, event: Events) -> Forms | None:
    return session.scalar(select(Forms).where(Forms.event_id == event.id))


def _sync_form(session: Session, event: Events, wanted: FormType) -> None:
    """Registration or none, from the request, as ``PUT /forms/{id}`` switches it."""
    form = _form(session, event)
    if form is None:
        return
    if wanted == FormType.NONE and form.form_type != FormType.NONE:
        form.form_type = FormType.NONE
        form.registration_status = FormRegistrationStatus.NOT_OPEN
        # Nobody is accepted without registration: an accepted-only link would stay hidden for good.
        if event.meeting_url_visibility == EventsMeetingUrlVisibility.ACCEPTED:
            event.meeting_url_visibility = EventsMeetingUrlVisibility.PUBLIC
    elif wanted != FormType.NONE and form.form_type == FormType.NONE:
        form.form_type = FormType.REGISTRATION
        form.registration_status = FormRegistrationStatus.NOT_OPEN


def settings(session: Session, event: Events) -> dict:
    """The event's own settings, as the pipeline shows them."""
    form = _form(session, event)
    return {
        "level": event.level.value,
        "meeting_url_visibility": event.meeting_url_visibility.value,
        "takes_registrations": form is not None and form.form_type != FormType.NONE,
    }


def save_settings(
    session: Session,
    actor: Members,
    request: EventRequests,
    changes: dict,
    *,
    allow_published: bool = False,
    takes_registrations: bool | None = None,
) -> dict:
    """Set the event's own settings (draft, or published when amending). Returns what changed, as ``{field: [from, to]}``."""
    event = get_event(session, request)
    allowed = holds(request) or (allow_published and request.stage == EventRequestStage.PUBLISHED)
    if event is None or not allowed:
        raise PipelineConflict("no_event_yet", "The event is made when the request is submitted")
    before = settings(session, event)
    has_registration = before["takes_registrations"] if takes_registrations is None else takes_registrations
    if changes.get("level") is not None:
        event.level = EventsLevel(changes["level"])
    if changes.get("meeting_url_visibility") is not None:
        if changes["meeting_url_visibility"] == "accepted" and not has_registration:
            raise PipelineConflict(
                "accepted_needs_registration",
                "Only an event that takes registrations can show its link to accepted members",
            )
        event.meeting_url_visibility = EventsMeetingUrlVisibility(changes["meeting_url_visibility"])
    session.flush()
    after = settings(session, event)
    changed = {key: [before[key], after[key]] for key in SETTINGS if before[key] != after[key]}
    if changed:
        event_history.record(session, event, EventHistoryAction.EDITED, actor, changed)
    return changed


def publish(session: Session, actor: Members, request: EventRequests, open_registration: bool = True) -> Events:
    """The same event goes public: made now if the request somehow has none, copied once more, then published.

    Registration opens with it unless ``open_registration`` is false; the
    Events page opens it later. An event that takes no registrations ignores it.
    """
    event = ensure(session, request, actor)
    sync(session, request)
    old = event.status
    event.status = EventsStatus.PUBLISHED
    if event.published_at is None:
        event.published_at = event_lifecycle.utc_now()
    event.cancelled_at = None
    form = _form(session, event)
    opened = form is not None and form.form_type != FormType.NONE and open_registration
    if form is not None and form.form_type != FormType.NONE:
        form.registration_status = FormRegistrationStatus.OPEN if opened else FormRegistrationStatus.NOT_OPEN
    event_history.record(
        session,
        event,
        EventHistoryAction.STATUS_CHANGED,
        actor,
        {"status": [old.value, "published"], "registration_opened": opened},
    )
    session.flush()
    return event


def drop(session: Session, request: EventRequests) -> int | None:
    """A cancelled request never publishes: its draft event goes. Returns the deleted event's id.

    The request is unlinked first; deleting the event would otherwise take the
    request with it (``fk_event_requests_event`` cascades).
    """
    event = get_event(session, request)
    request.event_id = None
    session.flush()
    if event is None or event.status != EventsStatus.DRAFT:
        return None
    event_id = event.id
    events_queries.delete_event(session, event_id)
    logger.info("Request %s cancelled; its draft event %s deleted", request.id, event_id)
    return event_id


def held_by(session: Session, event_id: int) -> EventRequests | None:
    """The request still shaping this event, if one is."""
    request = queries.get_request_for_event(session, event_id)
    return request if request is not None and holds(request) else None


def refuse_if_held(session: Session, event_id: int) -> None:
    """The Events page cannot change what the pipeline writes, nor publish or delete a pipeline draft."""
    request = held_by(session, event_id)
    if request is not None:
        raise PipelineConflict(
            "in_pipeline",
            f"This event is still in the events pipeline. Change and publish it from its request ({request.id}).",
        )


def backfill(session: Session) -> int:
    """Give every submitted, unpublished request its draft event. Returns how many were made.

    Requests submitted before events were made at submit have none. Each is made
    in a savepoint, so one that cannot be built is logged and the rest go on.
    """
    missing = session.scalars(
        select(EventRequests).where(
            EventRequests.event_id.is_(None),
            EventRequests.submitted_at.is_not(None),
            EventRequests.stage.in_(HOLDING_STAGES),
        )
    ).all()
    made = 0
    for request in missing:
        if not can_build(request):
            # Publish refuses it the same way (no_points_tier); logged quietly, the sweep runs every few minutes.
            logger.debug("Request %s has no dates or points tier; no draft event made yet", request.id)
            continue
        try:
            with session.begin_nested():
                # A publish or cancel may have got there first: lock the row and look again.
                locked = session.scalar(
                    select(EventRequests)
                    .where(EventRequests.id == request.id)
                    .with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                )
                if locked is None or locked.event_id is not None or locked.stage not in HOLDING_STAGES:
                    continue
                ensure(session, locked, None)
            made += 1
        except Exception:
            logger.exception("Could not make the draft event of request %s", request.id)
    return made

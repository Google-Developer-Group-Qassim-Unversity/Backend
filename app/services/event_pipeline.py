"""The events pipeline's rules: which days can be booked, by whom, and what a request may do next.

Every day is bookable unless it falls in the lockout (today plus the next three
days, in Riyadh) or Logistics banned it. A booking holds its days for 24 hours
while it is a draft, and keeps them from submit until the event is published.
The time comes from ``event_pipeline_clock`` so tests can freeze it.

Correctness never waits for the sweep: a draft whose hold ran out already
counts as free here, even before anything has marked it.
"""

import logging
from contextlib import contextmanager
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from enum import Enum

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, selectinload

from app.DB import pipeline_teams as team_queries
from app.DB import departments as department_queries
from app.DB import event_pipeline as queries
from app.DB import actions as action_queries
from app.DB.schema import (
    Members,
    BookingBlocks,
    BumpOutcome,
    Departments,
    EventRequestLocationScope,
    EventRequests,
    EventRequestStage,
    EventRequestTasks,
    EventRequestTaskStatus,
    EventRequestUndatedReason,
    PipelineHistoryAction,
    PipelineNotificationKind,
    PipelinePenalties,
    PipelineTeam,
)
from app import booking_days
from app.config import config
from app.exceptions import DepartmentForbidden, IncompleteRequest, NotFound, PipelineConflict
from app.services import event_briefs
from app.services import event_deliverables
from app.services.event_follow_ups import FollowUps
from app.services import event_pipeline_clock as clock
from app.services import google_meet
from app.services import pipeline_history as history
from app.services import pipeline_kpi
from app.services import pipeline_calendar
from app.services import pipeline_event
from app.services import pipeline_notion as notion
from app.services import pipeline_notifications as notifications
from app.services.pipeline_notifications import PendingEmail
from app.services.permissions.catalogue import Perm
from app.services.permissions.dependencies import Caller
from app.semesters import current_semester

logger = logging.getLogger(__name__)

# Today and the next three days can never be booked; the first bookable day is today + 4.
LOCKOUT_DAYS = 4
# The widest window one calendar read may ask for.
MAX_CALENDAR_DAYS = 120
# The most days one request can book. It counts the days used, not the stretch they are spread over.
MAX_BOOKING_DAYS = 4
HOLD = timedelta(hours=24)
# How long before a hold ends its department is warned.
HOLD_WARNING = timedelta(hours=4)

# Official working hours: Sunday to Thursday, 08:00 to 15:00 (Python weekday: Monday is 0).
OFFICIAL_DAYS = {6, 0, 1, 2, 3}
OFFICIAL_START = time(8, 0)
OFFICIAL_END = time(15, 0)


class DayStatus(str, Enum):
    LOCKED = "locked"
    BANNED = "banned"
    OPEN = "open"
    HELD = "held"
    BOOKED = "booked"
    PUBLISHED = "published"


@dataclass
class CalendarDay:
    date: date
    status: DayStatus
    block: BookingBlocks | None = None
    requests: list[EventRequests] = field(default_factory=list)


def first_bookable_day() -> date:
    return clock.today() + timedelta(days=LOCKOUT_DAYS)


def check_range(start: date, end: date, limit: int = MAX_CALENDAR_DAYS) -> None:
    if end < start:
        raise PipelineConflict("bad_range", "The end date is before the start date", 422)
    if (end - start).days + 1 > limit:
        raise PipelineConflict("range_too_long", f"At most {limit} days at once", 422)


def range_days(start: date, end: date) -> list[date]:
    """The days a client books when it sends only the first and the last."""
    check_range(start, end, MAX_BOOKING_DAYS)
    return booking_days.between(start, end)


def check_days(days: Sequence[date]) -> None:
    if not days:
        raise PipelineConflict("no_days", "Pick at least one day", 422)
    if len(days) > MAX_BOOKING_DAYS:
        raise PipelineConflict("range_too_long", f"At most {MAX_BOOKING_DAYS} days for one event", 422)


def takes_its_days(request: EventRequests, now: datetime) -> bool:
    """Whether the request's dates are taken right now.

    A draft only while its hold lasts; any later stage until it is published,
    and a published event keeps them for good.
    """
    if request.start_date is None or request.stage == EventRequestStage.CANCELLED:
        return False
    if request.stage == EventRequestStage.DRAFT:
        return request.hold_expires_at is not None and request.hold_expires_at > now
    return True


def _day_status_for(request: EventRequests) -> DayStatus:
    if request.stage == EventRequestStage.PUBLISHED:
        return DayStatus.PUBLISHED
    if request.stage == EventRequestStage.DRAFT:
        return DayStatus.HELD
    return DayStatus.BOOKED


_PRIORITY = [DayStatus.PUBLISHED, DayStatus.BOOKED, DayStatus.HELD]


def calendar(session: Session, start: date, end: date) -> list[CalendarDay]:
    check_range(start, end)
    now = clock.now()
    bans = {ban.date: ban for ban in queries.get_bans(session, start, end)}
    taking = [r for r in queries.get_dated_requests(session, start, end) if takes_its_days(r, now)]
    first_open = first_bookable_day()
    days = []
    for day in booking_days.between(start, end):
        on_day = [r for r in taking if day in (r.dates or ())]
        if day in bans:
            days.append(CalendarDay(day, DayStatus.BANNED, bans[day].block, on_day))
        elif on_day:
            status = min((_day_status_for(r) for r in on_day), key=_PRIORITY.index)
            days.append(CalendarDay(day, status, None, on_day))
        elif day < first_open:
            days.append(CalendarDay(day, DayStatus.LOCKED))
        else:
            days.append(CalendarDay(day, DayStatus.OPEN))
    return days


def team_department_id(session: Session, team: PipelineTeam) -> int:
    """The department playing ``team`` this semester: the one whose name contains the team's name."""
    found = team_queries.get_team_candidates(session)[team]
    if len(found) == 1:
        return found[0].id
    if not found:
        detail = f"No department this semester has '{team.value}' in its name"
    else:
        detail = f"More than one department this semester has '{team.value}' in its name: " + ", ".join(
            d.name for d in found
        )
    raise PipelineConflict("team_not_set", f"{detail}. Rename one in Club structure.")


# The permission to work each team's requests.
TEAM_PERMS = {
    PipelineTeam.DESIGN: Perm.PIPELINE_DESIGN,
    PipelineTeam.LOGISTICS: Perm.PIPELINE_LOGISTICS,
    PipelineTeam.MEDIA: Perm.PIPELINE_MEDIA,
}

# Club-wide permissions that let a holder see and act across all departments' requests.
CLUB_OVERSIGHT_PERMS = (
    Perm.PIPELINE_VIEW_ALL,
    Perm.PIPELINE_EDIT_ANY_REQUEST,
    Perm.PIPELINE_REDATE_ANY,
    Perm.PIPELINE_OVERRIDE_BOOKINGS,
    Perm.PIPELINE_EDIT_CONFIRMATION,
    Perm.PIPELINE_REOPEN_TASKS,
    Perm.PIPELINE_PUBLISH_EARLY,
    Perm.PIPELINE_DELETE_ANY,
)

# Department-scoped pipeline permissions.
DEPT_PIPELINE_PERMS = (
    Perm.PIPELINE_REQUEST,
    Perm.PIPELINE_EDIT_SUBMITTED,
    Perm.PIPELINE_REDATE,
    Perm.PIPELINE_EDIT_EVENT_SETTINGS,
    Perm.PIPELINE_EDIT_PUBLISHED,
)


def can_request_for(caller: Caller, department_id: int) -> bool:
    """Whether the caller books, fills in and publishes this department's requests."""
    return caller.access.can(Perm.PIPELINE_REQUEST, department_id)


def require_request_for(caller: Caller, department_id: int) -> None:
    if not can_request_for(caller, department_id):
        raise DepartmentForbidden(department_id)


def can_redate_held(caller: Caller, request: EventRequests) -> bool:
    """Whether the caller can move dates on a request that still holds its days."""
    return caller.access.can(Perm.PIPELINE_REDATE, request.department_id) or caller.access.can(Perm.PIPELINE_REDATE_ANY)


def has_pipeline_access(caller: Caller) -> bool:
    """Whether the pipeline has anything for the caller: requesting, editing, overseeing, or working a team."""
    return (
        any(caller.access.can(p) for p in DEPT_PIPELINE_PERMS)
        or any(caller.access.can(p) for p in TEAM_PERMS.values())
        or any(caller.access.can(p) for p in CLUB_OVERSIGHT_PERMS)
        or caller.access.can(Perm.PIPELINE_BANS)
        or caller.access.can(Perm.PIPELINE_ANSWER_EXCEPTIONS)
        or caller.access.can(Perm.PIPELINE_OVERRIDE_LOCKOUT)
    )


def require_team(session: Session, caller: Caller, team: PipelineTeam) -> int:
    """The department playing ``team``, if the caller can work that team's requests."""
    department_id = team_department_id(session, team)
    if not caller.access.can(TEAM_PERMS[team]):
        raise DepartmentForbidden(department_id)
    return department_id


# --------------------------------------------------------------------------- bans


def _check_ban_days(days: list[date]) -> list[date]:
    unique = sorted(set(days))
    if not unique:
        raise PipelineConflict("no_days", "Pick at least one day", 422)
    if unique[0] < clock.today():
        raise PipelineConflict("day_in_past", "Days in the past cannot be banned or unbanned", 422)
    check_range(unique[0], unique[-1], 366)
    return unique


def ban(session: Session, caller: Caller, days: list[date], reason: str) -> tuple[BookingBlocks, list[EventRequests]]:
    """Close ``days`` as one block, and take them away from every request covering one of them.

    A day already closed moves to the new block. Taking the days applies at any
    stage before publish: the request keeps everything else, loses its dates
    and says why. Returns the block and the requests that lost their dates, so
    the caller can tell their teams.
    """
    caller.access.require(Perm.PIPELINE_BANS)
    unique = _check_ban_days(days)
    reason = reason.strip()
    if not reason:
        raise PipelineConflict("no_reason", "Say why these days are closed", 422)
    block = queries.block_days(session, unique, reason, caller.member.id)
    history.record(
        session,
        PipelineHistoryAction.DAYS_BANNED,
        caller.member,
        details={"dates": [d.isoformat() for d in unique], "reason": reason, "block_id": block.id},
    )
    undated = _undate_requests_on(session, caller, unique, reason)
    logger.info(
        "Block %s closed %d day(s) from %s to %s; %d request(s) lost their dates",
        block.id,
        len(unique),
        unique[0],
        unique[-1],
        len(undated),
    )
    return block, undated


def _undate_requests_on(session: Session, caller: Caller, days: list[date], reason: str) -> list[EventRequests]:
    undated = []
    for request in queries.get_dated_requests(session, days[0], days[-1], lock=True):
        if request.stage == EventRequestStage.PUBLISHED:
            continue
        if set(days) & set(request.dates or ()):
            lost = booking_days.details(request.dates)
            _undate(request, EventRequestUndatedReason.DAY_BANNED)
            history.record(
                session, PipelineHistoryAction.DATES_BANNED, caller.member, request, {**lost, "reason": reason}
            )
            notifications.notify(
                session,
                request.department_id,
                request,
                PipelineNotificationKind.DATES_BANNED,
                {**lost, "reason": reason},
            )
            notion.mark(session, request)
            _changed(session, request)
            undated.append(request)
    return undated


def unban(session: Session, caller: Caller, days: list[date]) -> int:
    """Reopen single days, whichever blocks they are in. A block left with no days goes."""
    caller.access.require(Perm.PIPELINE_BANS)
    unique = _check_ban_days(days)
    removed = queries.unban_days(session, unique)
    history.record(
        session, PipelineHistoryAction.DAYS_UNBANNED, caller.member, details={"dates": [d.isoformat() for d in unique]}
    )
    logger.info("Unbanned %d day(s)", removed)
    return removed


def get_block(session: Session, block_id: str) -> BookingBlocks:
    block = queries.get_block(session, block_id, lock=True)
    if block is None:
        raise NotFound("Booking block", block_id)
    return block


def edit_block(session: Session, caller: Caller, block: BookingBlocks, reason: str) -> None:
    """Change why a block's days are closed. The days stay as they are."""
    caller.access.require(Perm.PIPELINE_BANS)
    reason = reason.strip()
    if not reason:
        raise PipelineConflict("no_reason", "Say why these days are closed", 422)
    history.record(
        session,
        PipelineHistoryAction.BLOCK_EDITED,
        caller.member,
        details={"block_id": block.id, "from": block.reason, "to": reason},
    )
    block.reason = reason
    session.flush()


def remove_block(session: Session, caller: Caller, block: BookingBlocks) -> int:
    """Reopen every day of a block. Past days stay closed: they are the record of what was closed.

    Requests that lost a day to it do not get it back.
    """
    caller.access.require(Perm.PIPELINE_BANS)
    today = clock.today()
    future = [ban.date for ban in block.days if ban.date >= today]
    if not future:
        raise PipelineConflict("day_in_past", "Every day of this block is in the past", 422)
    if len(future) < len(block.days):
        removed = queries.unban_days(session, future)
    else:
        removed = len(block.days)
        queries.delete_block(session, block)
    history.record(
        session,
        PipelineHistoryAction.DAYS_UNBANNED,
        caller.member,
        details={"dates": [d.isoformat() for d in future], "block_id": block.id, "reason": block.reason},
    )
    logger.info("Block %s: reopened %d day(s)", block.id, removed)
    return removed


def _changed(session: Session, request: EventRequests) -> None:
    """After any change to a request: its calendar entry is due a write, and its draft event follows it."""
    pipeline_calendar.mark(session, request)
    pipeline_event.sync(session, request)


def _undate(request: EventRequests, reason: EventRequestUndatedReason) -> None:
    request.dates = None
    request.hold_expires_at = None
    request.undated_reason = reason


# --------------------------------------------------------------------------- booking


# MySQL's "Lock wait timeout exceeded" (innodb_lock_wait_timeout, 50s by default).
LOCK_WAIT_TIMEOUT = 1205


@contextmanager
def booking_lock(session: Session):
    """Hold the booking lock for a change to who holds which day. Commit inside it; the commit releases it."""
    try:
        queries.lock_pipeline(session, "booking")
    except OperationalError as error:
        if error.orig is not None and error.orig.args and error.orig.args[0] == LOCK_WAIT_TIMEOUT:
            raise PipelineConflict("busy", "The calendar is busy. Try again in a moment.", 503) from error
        raise
    yield


def overlapping(
    session: Session, days: Sequence[date], ignore_id: str | None = None, lock: bool = False
) -> list[EventRequests]:
    """The requests holding any of ``days`` right now. One on the days between them is not in the way."""
    now, wanted = clock.now(), set(days)
    return [
        r
        for r in queries.get_dated_requests(session, min(days), max(days), lock=lock)
        if r.id != ignore_id and takes_its_days(r, now) and wanted & set(r.dates or ())
    ]


def closed_days(session: Session, days: Iterable[date]) -> list[date]:
    """Which of ``days`` Logistics closed, among those that haven't passed. Nothing may be put on them."""
    ahead = {day for day in days if day >= clock.today()}
    if not ahead:
        return []
    return [ban.date for ban in queries.get_bans(session, min(ahead), max(ahead), lock=True) if ban.date in ahead]


def refuse_closed(session: Session, days: Iterable[date], already_on: Iterable[date] = ()) -> None:
    """A closed day is closed for everyone, whatever they hold: it is reopened first (``pipeline.bans``).

    ``already_on`` are the days the event sits on now. Closing a day leaves a
    published event where it is, so staying on one is not booking it.
    """
    new = set(days) - set(already_on)
    if closed_days(session, new):
        raise PipelineConflict("day_banned", "One of these days is closed. Reopen it first.")


def check_bookable(
    session: Session,
    caller: Caller,
    days: Sequence[date],
    ignore_id: str | None,
    bumps: dict[str, BumpOutcome] | None = None,
    *,
    booking_rules: bool = True,
) -> list[EventRequests]:
    """Whether ``days`` can be booked; returns the requests to bump off them.

    Only the days themselves count: one between them may be closed or someone else's.

    ``booking_rules=False`` (an edit on the Events page) checks only that no
    other request holds those days: how many there are and the lockout are rules for
    booking a request, not for moving an event that already exists. Its caller
    checks closed days itself.

    The number of days binds everyone. ``pipeline.override_lockout`` bypasses the 4-day
    lockout. Nothing bypasses a closed day (``refuse_closed``).
    ``pipeline.override_bookings`` lets the caller book over other requests when
    ``bumps`` says what happens to each one of them (``None``: this change
    cannot bump, so a taken day is refused).
    ``keep`` leaves an existing request untouched, allowing both bookings to
    coexist. A published event may only be kept.
    """
    if booking_rules:
        check_days(days)
    if booking_rules and days[0] < first_bookable_day() and not caller.access.can(Perm.PIPELINE_OVERRIDE_LOCKOUT):
        raise PipelineConflict(
            "day_locked", f"The first day you can book is {first_bookable_day().isoformat()}", status_code=409
        )
    if booking_rules:
        moving = session.get(EventRequests, ignore_id) if ignore_id else None
        held = moving.dates if moving is not None and takes_its_days(moving, clock.now()) else None
        refuse_closed(session, days, held or ())
    can_override = caller.access.can(Perm.PIPELINE_OVERRIDE_BOOKINGS)
    taking = overlapping(session, days, ignore_id, lock=True)
    if not taking:
        return []
    if not can_override or bumps is None:
        raise PipelineConflict("day_taken", "One of these days is already taken")
    if set(bumps) != {r.id for r in taking}:
        raise PipelineConflict(
            "overlap_undecided", "Other requests hold these days; choose what happens to each of them"
        )
    if any(r.stage == EventRequestStage.PUBLISHED and bumps[r.id] != BumpOutcome.KEEP for r in taking):
        raise PipelineConflict("day_published", "A published event can only be kept")
    return [r for r in taking if bumps[r.id] != BumpOutcome.KEEP]


def bump(
    session: Session, caller: Caller, request: EventRequests, outcome: BumpOutcome, by: EventRequests
) -> PendingEmail | None:
    """A super admin booked ``by`` over ``request``'s days: reschedule or cancel it, and tell its department.

    Rescheduling sends it back to a draft holding no dates, whatever stage it
    reached. Its details and briefs stay; the teams' parts go back to briefs
    and Logistics' confirmation, made for the old dates, is dropped. The
    department books new dates and submits again.
    """
    lost = booking_days.details(request.dates)
    details = {**lost, "outcome": outcome.value, "by_request_id": by.id, "by_department_id": by.department_id}
    history.record(session, PipelineHistoryAction.OVERRIDDEN, caller.member, request, details)
    notion.mark(session, request)
    _changed(session, request)
    if outcome == BumpOutcome.CANCEL:
        request.stage = EventRequestStage.CANCELLED
        # A cancelled request holds no dates; the lost ones are in its history.
        request.dates = None
        request.day_modes = None
        request.hold_expires_at = None
        request.return_due_at = None
        request.cancelled_at = clock.now()
        request.cancelled_by = caller.member.id
        pipeline_event.drop(session, request)
    else:
        request.stage = EventRequestStage.DRAFT
        request.return_due_at = None
        _undate(request, EventRequestUndatedReason.OVERRIDDEN)
        for task in request.tasks:
            task.status = EventRequestTaskStatus.BRIEF
            task.opened_at = None
            task.done_at = None
            task.done_by = None
            _drop_holder(task)
            if task.team == PipelineTeam.LOGISTICS:
                task.deliverable = None
                task.deliverable_version = None
        # Again now it is a draft without dates: the event keeps its last good copy.
        pipeline_event.sync(session, request)
    notifications.notify(session, request.department_id, request, PipelineNotificationKind.OVERRIDDEN, details)
    session.flush()
    logger.info("Request %s bumped (%s) by request %s", request.id, outcome.value, by.id)
    return notifications.department_email(
        session,
        request.department_id,
        request,
        PipelineNotificationKind.OVERRIDDEN,
        caller.member,
        changes=[{"field": field, "from": day, "to": None} for field, day in lost.items()],
    )


def check_one_live_hold(session: Session, department_id: int, ignore_id: str | None = None) -> None:
    held = [
        r for r in queries.get_department_drafts_with_hold(session, department_id, clock.now()) if r.id != ignore_id
    ]
    if held:
        raise PipelineConflict(
            "hold_exists", f"Your department already holds dates for request {held[0].id}; finish or cancel it first"
        )


def book(
    session: Session,
    caller: Caller,
    department_id: int,
    days: Sequence[date],
    bumps: dict[str, BumpOutcome] | None = None,
) -> tuple[EventRequests, FollowUps]:
    """Create a draft holding ``days`` for 24 hours. Call inside ``booking_lock``.

    Returns the request and its post-commit ``FollowUps`` (including bumped requests).
    """
    require_request_for(caller, department_id)
    if session.get(Departments, department_id) is None:
        raise NotFound("Department", department_id)
    check_one_live_hold(session, department_id)
    days = booking_days.ordered(days)
    bumped = check_bookable(session, caller, days, None, bumps or {})
    request = hold(session, caller.member, department_id, days, requested_by=caller.member.id)
    emails = [bump(session, caller, r, (bumps or {})[r.id], request) for r in bumped]
    return request, FollowUps(emails=emails, notion=list(bumped), calendar=[*(r.id for r in bumped), request.id])


def hold(
    session: Session, actor: Members, department_id: int, days: Sequence[date], *, requested_by: int
) -> EventRequests:
    """A new draft holding ``days`` for 24 hours. The caller checked the days, inside ``booking_lock``."""
    request = EventRequests(
        department_id=department_id,
        requested_by=requested_by,
        stage=EventRequestStage.DRAFT,
        dates=list(days),
        hold_expires_at=clock.now() + HOLD,
    )
    session.add(request)
    session.flush()
    history.record(session, PipelineHistoryAction.BOOKED, actor, request, booking_days.details(days))
    _changed(session, request)
    logger.info("Request %s booked %s for department %s", request.id, booking_days.iso(days), department_id)
    return request


def redate(
    session: Session,
    caller: Caller,
    request: EventRequests,
    days: Sequence[date],
    bumps: dict[str, BumpOutcome] | None = None,
) -> FollowUps:
    """Give a request new dates. Call inside ``booking_lock``.

    A draft gets a fresh 24-hour hold. A request that lost its dates can be
    re-dated by anyone holding ``pipeline.request`` for its department; moving
    dates on a request that still holds them requires ``pipeline.redate`` (dept)
    or ``pipeline.redate_any`` (club). Returns post-commit ``FollowUps``.
    """
    if request.stage in (EventRequestStage.PUBLISHED, EventRequestStage.CANCELLED):
        raise PipelineConflict("not_redatable", "This request can no longer change its dates")
    holds_dates = takes_its_days(request, clock.now())
    if holds_dates:
        if not can_redate_held(caller, request):
            if not can_request_for(caller, request.department_id):
                raise DepartmentForbidden(request.department_id)
            raise PipelineConflict("still_held", "This request still holds its dates")
    elif not (can_request_for(caller, request.department_id) or can_redate_held(caller, request)):
        raise DepartmentForbidden(request.department_id)
    is_draft = request.stage == EventRequestStage.DRAFT
    if is_draft:
        check_one_live_hold(session, request.department_id, ignore_id=request.id)
    old, days = request.dates, booking_days.ordered(days)
    bumped = check_bookable(session, caller, days, request.id, bumps or {})
    history.record(session, PipelineHistoryAction.REDATED, caller.member, request, booking_days.move_details(old, days))
    old_modes = dict(request.day_modes or {})
    request.dates = days
    request.hold_expires_at = clock.now() + HOLD if is_draft else None
    request.hold_warned_at = None
    request.undated_reason = None
    # Keep modes for overlapping days; on a submitted request fill newly added days with the prior mode pattern.
    if old_modes:
        new_days = [d.isoformat() for d in days]
        kept = {k: v for k, v in old_modes.items() if k in new_days}
        if not is_draft:
            distinct = set(old_modes.values())
            fallback = next(iter(distinct)) if len(distinct) == 1 else "on_site"
            for day_key in new_days:
                kept.setdefault(day_key, fallback)
        request.day_modes = kept or None
    check_official_eligibility(request.is_official, request.location_scope, request.day_modes)
    # Keep Logistics' saved confirmation dates aligned so draft/event projection never drifts.
    logistics = get_task(request, PipelineTeam.LOGISTICS)
    if logistics is not None and logistics.deliverable is not None:
        conf = event_deliverables.LogisticsDeliverableV1.model_validate(logistics.deliverable)
        conf.set_dates(days)
        if request.day_modes:
            conf.day_modes = {date.fromisoformat(k): v for k, v in request.day_modes.items()}
        logistics.deliverable = conf.model_dump(mode="json")

    emails: list[PendingEmail | None] = [bump(session, caller, r, (bumps or {})[r.id], request) for r in bumped]
    if not is_draft and old != days:
        changes = booking_days.changes(old, days)
        now = clock.now()
        at_text = now.isoformat()
        at_iso = at_text if at_text.endswith("Z") or "+" in at_text else f"{at_text}Z"
        change_summary = {
            "at": at_iso,
            "actor": {"member_id": caller.member.id, "name": caller.member.name},
            "reason": "",
            "changes": changes,
            "action": "notify",
        }
        teams_map = team_queries.get_teams(session)
        for team in ALL_TEAMS:
            task = get_task(request, team)
            if task is None or task.status == EventRequestTaskStatus.BRIEF:
                continue
            task.last_change = dict(change_summary)
            dept = teams_map.get(team)
            if dept is None:
                continue
            notifications.notify(
                session,
                dept.id,
                request,
                PipelineNotificationKind.REQUEST_AMENDED,
                {"team": team.value, "changes": changes},
            )
            emails.append(
                notifications.department_email(
                    session, dept.id, request, PipelineNotificationKind.REQUEST_AMENDED, caller.member, changes=changes
                )
            )
        if not caller.access.holds(Perm.PIPELINE_REQUEST, request.department_id):
            notifications.notify(
                session, request.department_id, request, PipelineNotificationKind.REQUEST_AMENDED, {"changes": changes}
            )
            emails.append(
                notifications.department_email(
                    session,
                    request.department_id,
                    request,
                    PipelineNotificationKind.REQUEST_AMENDED,
                    caller.member,
                    changes=changes,
                )
            )

    notion.mark(session, request)
    _changed(session, request)
    session.flush()
    logger.info("Request %s re-dated to %s", request.id, booking_days.iso(days))
    meet_sync: list[tuple[str, dict, str, str | None]] = []
    if old != days:
        if logistics is not None and logistics.deliverable and logistics.deliverable.get("meet_event_id"):
            title, description = meet_title(request, logistics)
            meet_sync.append((request.id, dict(logistics.deliverable), title, description))
    return FollowUps(
        emails=emails, notion=[*bumped, request], calendar=[*(r.id for r in bumped), request.id], meet_sync=meet_sync
    )


def can_cancel_for(caller: Caller, department_id: int) -> bool:
    """Whether the caller can cancel or delete this department's requests."""
    return can_request_for(caller, department_id) or caller.access.can(Perm.PIPELINE_DELETE_ANY)


def can_cancel(caller: Caller, request: EventRequests) -> bool:
    """The requesting department, or a ``pipeline.delete_any`` holder, can drop a request before publish."""
    return can_cancel_for(caller, request.department_id) and request.stage not in (
        EventRequestStage.PUBLISHED,
        EventRequestStage.CANCELLED,
    )


def cancel(session: Session, caller: Caller, request: EventRequests) -> FollowUps:
    """Drop a request, wherever it is in the pipeline.

    It gives up its dates, so the days are free again, and stops every team's
    work on it: each team it had reached is told, and Design's Notion card says
    it was cancelled. It stays readable until someone deletes it for good.
    """
    if not can_cancel_for(caller, request.department_id):
        raise DepartmentForbidden(request.department_id)
    if not can_cancel(caller, request):
        raise PipelineConflict("not_cancellable", f"A {request.stage.value} request cannot be cancelled")
    was = request.stage
    days = request.dates
    request.stage = EventRequestStage.CANCELLED
    request.dates = None
    request.hold_expires_at = None
    request.day_modes = None
    request.return_due_at = None
    request.cancelled_at = clock.now()
    request.cancelled_by = caller.member.id
    history.record(
        session,
        PipelineHistoryAction.CANCELLED,
        caller.member,
        request,
        {"stage": was.value, "dates": booking_days.ends(days)}
        | ({"days": booking_days.iso(days)} if booking_days.apart(days) else {}),
    )
    # The requesting department (a super admin may have cancelled it) and every team it had reached.
    teams = team_queries.get_teams(session)
    told: dict[int, str | None] = {request.department_id: None}
    for task in request.tasks:
        if task.status != EventRequestTaskStatus.BRIEF and task.team in teams:
            told.setdefault(teams[task.team].id, task.team.value)
    emails = []
    note = " · ".join(f"{first} → {last}" for first, last in booking_days.runs(days)) if days else None
    for department_id, team in told.items():
        notifications.notify(
            session, department_id, request, PipelineNotificationKind.CANCELLED, {"team": team} if team else None
        )
        if team is not None:
            emails.append(
                notifications.department_email(
                    session, department_id, request, PipelineNotificationKind.CANCELLED, caller.member, note
                )
            )
    notion.mark(session, request)
    pipeline_calendar.mark(session, request)
    # A cancelled request never publishes: its draft event goes.
    pipeline_event.drop(session, request)
    session.flush()
    logger.info("Request %s cancelled at %s by member %s", request.id, was.value, caller.member.id)
    return FollowUps(emails=emails, notion=[request], calendar=[request.id])


def can_delete(caller: Caller, request: EventRequests) -> bool:
    return request.stage == EventRequestStage.CANCELLED and can_cancel_for(caller, request.department_id)


def delete(session: Session, caller: Caller, request: EventRequests) -> FollowUps:
    """Delete a cancelled request for good. Its history stays, with this as the last entry.

    Queues moving Design's Notion card to the trash and clearing any pending
    calendar entry once this commits.
    """
    if not can_cancel_for(caller, request.department_id):
        raise DepartmentForbidden(request.department_id)
    if not can_delete(caller, request):
        raise PipelineConflict("not_cancelled", "Only a cancelled request can be deleted; cancel it first")
    request_id = request.id
    design = get_task(request, PipelineTeam.DESIGN)
    page_id = design.notion_page_id if design else None
    history.record(session, PipelineHistoryAction.REQUEST_DELETED, caller.member, request)
    # Cancelling took its entry off already; this only matters if that write is still pending.
    _changed(session, request)
    queries.delete_request(session, request)
    logger.info("Request %s deleted by member %s", request_id, caller.member.id)
    return FollowUps(trash_notion_pages=[page_id] if page_id else [], calendar=[request_id])


# --------------------------------------------------------------------------- details

# A returned request is open to its team again until it is resubmitted.
EDITABLE_STAGES = {EventRequestStage.DRAFT, EventRequestStage.RETURNED}


def can_edit(caller: Caller, request: EventRequests) -> bool:
    """The team edits its draft, or its request Design returned. Once submitted, the teams work from it as it is."""
    return can_request_for(caller, request.department_id) and request.stage in EDITABLE_STAGES


def partner_options(session: Session) -> Sequence[Departments]:
    """The departments a request can partner with: this semester's, as an event's departments are picked."""
    semester = current_semester(session)
    return [] if semester is None else department_queries.get_semester_departments(session, semester.id)


def update_details(session: Session, caller: Caller, request: EventRequests, fields: dict) -> FollowUps:
    """Save any subset of the event details. Nothing is required until submit."""
    require_request_for(caller, request.department_id)
    if not can_edit(caller, request):
        raise PipelineConflict("not_editable", "The details are frozen once the request is submitted")

    partners = fields.pop("partner_department_ids", None)
    if "day_modes" in fields and fields["day_modes"] is not None:
        modes = {d.isoformat() if isinstance(d, date) else str(d): v for d, v in fields["day_modes"].items()}
        if not request.dates:
            raise PipelineConflict("no_dates", "Book dates before choosing each day's mode", 422)
        allowed = {d.isoformat() for d in request.dates}
        if not set(modes) <= allowed:
            raise PipelineConflict("mode_outside_dates", "Every day with a mode must be one of the booked days", 422)
        fields["day_modes"] = modes
    for key in ("is_official",):
        if key in fields and fields[key] is not None:
            fields[key] = int(fields[key])
    next_official = fields.get("is_official", request.is_official)
    next_scope = fields.get("location_scope", request.location_scope)
    next_modes = fields.get("day_modes", request.day_modes)
    check_official_eligibility(next_official, next_scope, next_modes)
    if fields.get("department_action_id") is not None or fields.get("member_action_id") is not None:
        check_points_tier(session, fields.get("department_action_id"), fields.get("member_action_id"))
    for key, value in fields.items():
        setattr(request, key, value)
    if partners is not None:
        if request.department_id in partners:
            raise PipelineConflict("self_partner", "A department cannot partner with itself", 422)
        if not set(partners) <= {d.id for d in partner_options(session)}:
            raise PipelineConflict("partner_not_this_semester", "A partner must be a department of this semester", 422)
        queries.set_partners(session, request, partners)
    history.record(session, PipelineHistoryAction.DETAILS_EDITED, caller.member, request)
    _changed(session, request)
    session.flush()
    return FollowUps(notion=[request], calendar=[request.id])


def check_official_eligibility(
    is_official: bool | int | None, location_scope: EventRequestLocationScope | str | None, day_modes: dict | None
) -> None:
    """Official certificates are only allowed for on-site university events (Row 4)."""
    if not is_official:
        return
    scope_val = location_scope.value if isinstance(location_scope, EventRequestLocationScope) else location_scope
    if scope_val == EventRequestLocationScope.OUTSIDE.value:
        raise PipelineConflict(
            "official_not_allowed", "Official events must be held inside the university (not off-campus)", 422
        )
    modes = set((day_modes or {}).values())
    if modes and "on_site" not in modes:
        raise PipelineConflict(
            "official_not_allowed", "Official events must be on-site at the university (not online)", 422
        )


def check_points_tier(session: Session, department_action_id: int | None, member_action_id: int | None) -> None:
    """A points tier is one of the pairs ``GET /actions`` offers as composite actions, both halves together."""
    pairs = {(d.id, m.id) for d, m in action_queries.get_composite_pairs(session)}
    if (department_action_id, member_action_id) not in pairs:
        raise PipelineConflict("not_a_points_tier", "Pick one of the points tiers", 422)


def within_official_hours(request: EventRequests) -> bool | None:
    """Whether every booked day is Sun-Thu and the daily times fit in 08:00-15:00."""
    if not request.dates or request.daily_start_time is None or request.daily_end_time is None:
        return None
    return all(d.weekday() in OFFICIAL_DAYS for d in request.dates) and (
        OFFICIAL_START <= request.daily_start_time and request.daily_end_time <= OFFICIAL_END
    )


# --------------------------------------------------------------------------- reading


def get_request_for(session: Session, caller: Caller, request_id: str, lock: bool = False) -> EventRequests:
    """A cancelled request still reads, read-only, until it is deleted."""
    request = queries.get_request(session, request_id, lock=lock)
    if request is None:
        raise NotFound("Event request", request_id)
    if not can_view(session, caller, request):
        raise DepartmentForbidden(request.department_id, "see requests of")
    return request


def can_view(session: Session, caller: Caller, request: EventRequests) -> bool:
    """The requesting department, anyone with club-wide pipeline oversight, and every team the request has reached."""
    if any(caller.access.can(p) for p in CLUB_OVERSIGHT_PERMS):
        return True
    if any(caller.access.can(p, request.department_id) for p in DEPT_PIPELINE_PERMS):
        return True
    return any(
        # A team whose turn was taken back (``hold_media``) can still open what it was told about.
        (task.status != EventRequestTaskStatus.BRIEF or task.opened_at is not None)
        and caller.access.can(TEAM_PERMS[task.team])
        for task in request.tasks
    )


def visible_department_ids(session: Session, caller: Caller) -> set[int] | None:
    """Whose requests and notifications the caller sees. ``None`` means every department."""
    if any(caller.access.can(p) for p in CLUB_OVERSIGHT_PERMS):
        return None
    visible: set[int] = set()
    for perm in DEPT_PIPELINE_PERMS:
        depts = caller.access.departments_for(perm)
        if depts is None:
            return None
        visible |= set(depts)
    teams = {d.id for team, d in team_queries.get_teams(session).items() if caller.access.can(TEAM_PERMS[team])}
    return visible | teams


def own_department_ids(caller: Caller) -> set[int]:
    """The departments the caller requests for as themselves, through their own roster.

    Everyone but a super admin: the same as ``visible_department_ids`` without
    the team departments. A super admin can request for every department, but
    only these are theirs.
    """
    return {d for d in caller.access.roles if caller.access.holds(Perm.PIPELINE_REQUEST, d)}


def own_teams(caller: Caller) -> list[PipelineTeam]:
    """The teams the caller works as themselves. A super admin steps in for the rest."""
    return [team for team in ALL_TEAMS if caller.access.holds(TEAM_PERMS[team])]


def notified_department_ids(session: Session, caller: Caller) -> set[int] | None:
    """Whose notifications belong in the caller's personal bell (``scope='mine'``).

    Holders of club-wide oversight permissions (including super admins) only get
    their own departments' and teams' notifications in ``mine``; the whole club
    reaches them when they explicitly switch to ``scope='club'``.
    """
    visible = visible_department_ids(session, caller)
    if visible is not None:
        return visible
    teams = team_queries.get_teams(session)
    return own_department_ids(caller) | {teams[team].id for team in own_teams(caller) if team in teams}


# --------------------------------------------------------------------------- briefs and submit

BRIEF_TEAMS = (PipelineTeam.DESIGN, PipelineTeam.LOGISTICS)


def get_task(request: EventRequests, team: PipelineTeam) -> EventRequestTasks | None:
    return next((task for task in request.tasks if task.team == team), None)


def ensure_task(session: Session, request: EventRequests, team: PipelineTeam) -> EventRequestTasks:
    task = get_task(request, team)
    if task is None:
        task = EventRequestTasks(request_id=request.id, team=team, status=EventRequestTaskStatus.BRIEF)
        request.tasks.append(task)
        session.flush()
    return task


def save_brief(session: Session, caller: Caller, request: EventRequests, team: PipelineTeam, brief: dict) -> FollowUps:
    """Save a draft brief as it is. Submit checks it."""
    require_request_for(caller, request.department_id)
    if team not in BRIEF_TEAMS:
        raise PipelineConflict("no_brief", f"The {team.value} team has no brief", 422)
    if not can_edit(caller, request):
        raise PipelineConflict("not_editable", "The briefs are frozen once the request is submitted")
    task = ensure_task(session, request, team)
    task.brief = event_briefs.clean_brief(team, brief)
    task.brief_version = event_briefs.BRIEF_VERSION
    history.record(session, PipelineHistoryAction.BRIEF_EDITED, caller.member, request, {"team": team.value})
    _changed(session, request)
    session.flush()
    return FollowUps(notion=[request], calendar=[request.id])


def submit(session: Session, caller: Caller, request: EventRequests) -> FollowUps:
    """Send a complete draft to Design and Logistics at the same moment.

    From here on the dates stay taken without a hold. Both teams get a
    notification and email once this commits.
    """
    require_request_for(caller, request.department_id)
    if request.stage != EventRequestStage.DRAFT:
        raise PipelineConflict("not_a_draft", "Only a draft can be submitted")
    if not takes_its_days(request, clock.now()):
        raise PipelineConflict("hold_expired", "The hold on your dates ran out; book dates again, then submit")
    for team in BRIEF_TEAMS:
        ensure_task(session, request, team)
    missing = event_briefs.missing_fields(request)
    if missing:
        raise IncompleteRequest(missing)
    check_official_eligibility(request.is_official, request.location_scope, request.day_modes)
    now = clock.now()
    request.stage = EventRequestStage.IN_REVIEW
    request.submitted_at = now
    request.submitted_by = caller.member.id
    history.record(session, PipelineHistoryAction.SUBMITTED, caller.member, request)
    request.hold_expires_at = None
    request.undated_reason = None
    for team in BRIEF_TEAMS:
        task = ensure_task(session, request, team)
        task.status = EventRequestTaskStatus.OPEN
        task.opened_at = now
    # The request becomes its event now, as a draft; a request sent back to draft keeps the one it had.
    pipeline_event.ensure(session, request, caller.member)
    notion.mark(session, request, reopened=True)
    _changed(session, request)
    session.flush()
    logger.info("Request %s submitted to Design and Logistics", request.id)
    emails = [
        reach_team(session, caller, request, team, PipelineNotificationKind.REQUEST_RECEIVED) for team in BRIEF_TEAMS
    ]
    return FollowUps(emails=emails, notion=[request], calendar=[request.id])


def reach_team(
    session: Session,
    caller: Caller,
    request: EventRequests,
    team: PipelineTeam,
    kind: PipelineNotificationKind,
    note: str | None = None,
) -> PendingEmail | None:
    """A request reached a team: notify its department and prepare its email."""
    department_id = team_department_id(session, team)
    notifications.notify(session, department_id, request, kind, {"team": team.value})
    return notifications.department_email(session, department_id, request, kind, caller.member, note)


# --------------------------------------------------------------------------- review, return, done

RETURN_WINDOW = timedelta(days=2)
FIX_WINDOW = timedelta(hours=12)
PENALTY_POINTS_PER_LATE_DAY = 1
ALL_TEAMS = (PipelineTeam.DESIGN, PipelineTeam.LOGISTICS, PipelineTeam.MEDIA)


def return_deadline(request: EventRequests) -> datetime | None:
    return request.submitted_at + RETURN_WINDOW if request.submitted_at else None


def can_return(session: Session, caller: Caller, request: EventRequests) -> bool:
    """Design can return a request once, within two days of receiving it."""
    if request.stage != EventRequestStage.IN_REVIEW:
        return False
    design = get_task(request, PipelineTeam.DESIGN)
    if design is None or design.status != EventRequestTaskStatus.OPEN:
        return False
    deadline = return_deadline(request)
    return (
        caller.access.can(Perm.PIPELINE_DESIGN)
        and request.return_count == 0
        and deadline is not None
        and clock.now() <= deadline
    )


def return_request(session: Session, caller: Caller, request: EventRequests, notes: str) -> FollowUps:
    if not can_return(session, caller, request):
        require_team(session, caller, PipelineTeam.DESIGN)
        raise PipelineConflict("cannot_return", "Design can return a request once, within two days of receiving it")
    now = clock.now()
    request.stage = EventRequestStage.RETURNED
    request.returned_at = now
    request.returned_by = caller.member.id
    history.record(session, PipelineHistoryAction.RETURNED, caller.member, request, {"notes": notes})
    request.return_due_at = now + FIX_WINDOW
    request.return_notes = notes
    request.return_count += 1
    task = get_task(request, PipelineTeam.DESIGN)
    task.status = EventRequestTaskStatus.RETURNED  # type: ignore[union-attr]
    notifications.notify(session, request.department_id, request, PipelineNotificationKind.RETURNED, {"notes": notes})
    notion.mark(session, request)
    _changed(session, request)
    session.flush()
    logger.info("Request %s returned by Design", request.id)
    email = notifications.department_email(
        session, request.department_id, request, PipelineNotificationKind.RETURNED, caller.member, notes
    )
    return FollowUps(emails=[email], notion=[request], calendar=[request.id])


def late_days(due: datetime, now: datetime) -> int:
    """Every started 24 hours after the due time is one late day."""
    if now <= due:
        return 0
    seconds = (now - due).total_seconds()
    return int(-(-seconds // 86400))


def record_penalty(session: Session, request: EventRequests, now: datetime) -> PipelinePenalties | None:
    """Create or grow the request's penalty to match how late it is. One row per request."""
    if request.return_due_at is None:
        return None
    days = late_days(request.return_due_at, now)
    if days == 0:
        return None
    penalty = session.scalar(
        select(PipelinePenalties).where(PipelinePenalties.request_id == request.id).with_for_update()
    )
    if penalty is None:
        penalty = PipelinePenalties(
            request_id=request.id,
            department_id=request.department_id,
            late_days=days,
            points=days * PENALTY_POINTS_PER_LATE_DAY,
            reason=f"Returned request {request.id} fixed {days} day(s) late",
        )
        session.add(penalty)
    elif penalty.late_days < days and penalty.applied_bonus_grant_id is None:
        penalty.late_days = days
        penalty.points = days * PENALTY_POINTS_PER_LATE_DAY
        penalty.reason = f"Returned request {request.id} fixed {days} day(s) late"
    session.flush()
    return penalty


def get_penalty(session: Session, request: EventRequests) -> PipelinePenalties | None:
    return session.scalar(select(PipelinePenalties).where(PipelinePenalties.request_id == request.id))


def resubmit(session: Session, caller: Caller, request: EventRequests) -> FollowUps:
    """The team fixed its returned request; it goes back to Design. Late costs points."""
    require_request_for(caller, request.department_id)
    if request.stage != EventRequestStage.RETURNED:
        raise PipelineConflict("not_returned", "Only a returned request can be resubmitted")
    missing = event_briefs.missing_fields(request)
    if missing:
        raise IncompleteRequest(missing)
    check_official_eligibility(request.is_official, request.location_scope, request.day_modes)
    now = clock.now()
    penalty = record_penalty(session, request, now)
    history.record(
        session,
        PipelineHistoryAction.RESUBMITTED,
        caller.member,
        request,
        {"late_days": penalty.late_days, "points": penalty.points} if penalty else None,
    )
    request.stage = EventRequestStage.IN_REVIEW
    request.return_due_at = None
    task = ensure_task(session, request, PipelineTeam.DESIGN)
    task.status = EventRequestTaskStatus.OPEN
    task.opened_at = now
    notion.mark(session, request, reopened=True)
    _changed(session, request)
    session.flush()
    logger.info("Request %s resubmitted to Design", request.id)
    email = reach_team(session, caller, request, PipelineTeam.DESIGN, PipelineNotificationKind.REQUEST_RECEIVED)
    return FollowUps(emails=[email], notion=[request], calendar=[request.id])


# While the teams are working on it (plus post-publish revisions when a task was reopened).
WORKING_STAGES = {EventRequestStage.IN_REVIEW, EventRequestStage.RETURNED, EventRequestStage.MEDIA}
COMPLETABLE_STAGES = WORKING_STAGES | {EventRequestStage.PUBLISHED}


def can_complete(session: Session, caller: Caller, request: EventRequests, team: PipelineTeam) -> bool:
    if request.stage not in COMPLETABLE_STAGES:
        return False
    task = get_task(request, team)
    if task is None or task.status != EventRequestTaskStatus.OPEN:
        return False
    return caller.access.can(TEAM_PERMS[team])


def _require_open_task(session: Session, caller: Caller, request: EventRequests, team: PipelineTeam) -> None:
    if not can_complete(session, caller, request, team):
        require_team(session, caller, team)
        if request.stage not in COMPLETABLE_STAGES:
            raise PipelineConflict(
                "cannot_complete", f"The request is {request.stage.value}; there is nothing to mark done"
            )
        raise PipelineConflict("cannot_complete", f"The {team.value} part is not open")


def _drop_holder(task: EventRequestTasks) -> None:
    task.taken_by = None
    task.taken_at = None
    task.expected_on = None


def take(
    session: Session, caller: Caller, request: EventRequests, team: PipelineTeam, expected_on: date | None
) -> FollowUps:
    """The caller says they have the team's part, and when they expect to finish it. Taking it again moves it to them.

    It is on the task itself, not in the history: shipped app builds know every history action by name.
    """
    _require_open_task(session, caller, request, team)
    if expected_on is not None and expected_on < clock.today():
        raise PipelineConflict("expected_in_past", "The expected day has passed", 422)
    task = get_task(request, team)
    assert task is not None
    if task.taken_by != caller.member.id:
        task.taken_by = caller.member.id
        task.taken_at = clock.now()
    task.expected_on = expected_on
    session.flush()
    session.expire(task, ["taken_by_member"])
    logger.info("Request %s: %s taken by member %s, expected %s", request.id, team.value, caller.member.id, expected_on)
    return FollowUps()


def leave(session: Session, caller: Caller, request: EventRequests, team: PipelineTeam) -> FollowUps:
    """Nobody has the team's part any more."""
    _require_open_task(session, caller, request, team)
    task = get_task(request, team)
    assert task is not None
    _drop_holder(task)
    session.flush()
    session.expire(task, ["taken_by_member"])
    return FollowUps()


def save_deliverable(
    session: Session, caller: Caller, request: EventRequests, team: PipelineTeam, deliverable: dict
) -> FollowUps:
    """Save Logistics' confirmation or Media's shares as a draft, while the part is open. Finishing checks it.

    Design hands over its poster through its own upload instead.

    Decision: saving a draft deliverable intentionally triggers no Notion,
    calendar, Meet, or cache sync. Deliverables remain editable drafts until
    ``complete()`` validates and applies them to the request and event.
    """
    if team not in (PipelineTeam.LOGISTICS, PipelineTeam.MEDIA):
        raise PipelineConflict("no_form", f"The {team.value} team hands over no form", 422)
    _require_open_task(session, caller, request, team)
    task = get_task(request, team)
    if team == PipelineTeam.LOGISTICS:
        saved = event_deliverables.logistics_confirmation(request, task)
        deliverable = event_deliverables.with_dates(deliverable, saved.dates if saved else None)
    parsed = event_deliverables.parse(team, deliverable)
    task.deliverable = parsed  # type: ignore[union-attr]
    task.deliverable_version = event_deliverables.DELIVERABLE_VERSION  # type: ignore[union-attr]
    # Media's drafts leave no history; where it shared goes on its task_done.
    if team == PipelineTeam.LOGISTICS:
        history.record(session, PipelineHistoryAction.CONFIRMATION_EDITED, caller.member, request)
    session.flush()
    return FollowUps()


# --------------------------------------------------------------------------- Meet links


def can_generate_meet(session: Session, caller: Caller, request: EventRequests) -> bool:
    """Logistics can have a Meet link made while confirming, or an editor holding ``pipeline.edit_confirmation``."""
    if not config.meet_enabled or request.stage == EventRequestStage.CANCELLED:
        return False
    if can_complete(session, caller, request, PipelineTeam.LOGISTICS):
        return True
    return caller.access.can(Perm.PIPELINE_EDIT_CONFIRMATION) and request.stage != EventRequestStage.DRAFT


def meet_schedule(request: EventRequests, task: EventRequestTasks) -> google_meet.Schedule:
    """When the confirmation says the event is: needed before a link can be made. Also needs an online day."""
    confirmation = event_deliverables.logistics_confirmation(request, task)
    assert confirmation is not None
    if "online" not in (confirmation.day_modes or {}).values():
        raise PipelineConflict("meet_not_online", "No day is online; a Meet link is only for online days", 422)
    if not confirmation.dates:
        raise PipelineConflict("meet_needs_dates", "Set the first and last day before generating a link", 422)
    if not (confirmation.daily_start_time and confirmation.daily_end_time):
        raise PipelineConflict("meet_needs_times", "Set the daily start and end times before generating a link", 422)
    return google_meet.Schedule(confirmation.dates, confirmation.daily_start_time, confirmation.daily_end_time)


def check_meet_generation(session: Session, caller: Caller, request: EventRequests) -> google_meet.Schedule:
    """Refuse before anything is created on the calendar: Logistics or ``pipeline.edit_confirmation``."""
    if not config.meet_enabled:
        raise PipelineConflict("meet_not_configured", "Generating Meet links is not set up on this server", 422)
    if not can_generate_meet(session, caller, request):
        _require_open_task(session, caller, request, PipelineTeam.LOGISTICS)
    task = ensure_task(session, request, PipelineTeam.LOGISTICS)
    return meet_schedule(request, task)


def meet_title(request: EventRequests, task: EventRequestTasks | None) -> tuple[str, str | None]:
    """The calendar event's title and description: the confirmed ones, else the request's."""
    confirmation = event_deliverables.logistics_confirmation(request, task) if task else None
    title = request.title or f"GDG event #{request.id[:8]}"
    description = confirmation.description if confirmation and confirmation.description else request.description
    return title, description


def set_meet_link(
    session: Session, caller: Caller, request: EventRequests, meeting: google_meet.Meeting
) -> tuple[str, bool]:
    """Keep the generated link on the confirmation and sync the event.

    Returns ``(replaced_meet_event_id, push_kicked)``.
    """
    check_meet_generation(session, caller, request)
    task = get_task(request, PipelineTeam.LOGISTICS)
    confirmation = event_deliverables.logistics_confirmation(request, task)
    assert task is not None and confirmation is not None
    replaced = confirmation.meet_event_id or ""
    confirmation.meet_link = meeting.meet_url
    confirmation.meet_event_id = meeting.event_id
    task.deliverable = confirmation.model_dump(mode="json")
    task.deliverable_version = event_deliverables.DELIVERABLE_VERSION
    history.record(
        session, PipelineHistoryAction.CONFIRMATION_EDITED, caller.member, request, {"meet_link": meeting.meet_url}
    )
    push_kicked = False
    if request.stage == EventRequestStage.PUBLISHED:
        push_kicked = pipeline_event.sync_published(session, request, caller.member, {"meeting_url"})
        pipeline_calendar.mark(session, request)
    elif task.status == EventRequestTaskStatus.DONE or task.reopened_at is not None:
        _changed(session, request)
    session.flush()
    logger.info("Request %s: Meet link %s generated", request.id, meeting.meet_url)
    return replaced, push_kicked


def generate_meet_link(session: Session, caller: Caller, request_id: str) -> tuple[EventRequests, FollowUps]:
    """Create a Meet room outside any DB lock, then lock and attach it to the request.

    Commits inside the lock so any DB failure rolls back and drops the stray
    calendar event; the caller passes the returned ``FollowUps`` to
    ``finish(..., commit=False)``.
    """
    request = get_request_for(session, caller, request_id)
    schedule = check_meet_generation(session, caller, request)
    title, description = meet_title(request, get_task(request, PipelineTeam.LOGISTICS))
    cohost_emails = [request.presenter_email] if request.presenter_email else ()
    try:
        meeting = google_meet.create_meeting(title, description, schedule, cohost_emails=cohost_emails)
    except google_meet.MeetError as error:
        logger.error("Request %s: Google refused the Meet link (%s)", request_id, error)
        raise PipelineConflict("meet_failed", f"Google could not create the link: {error}", 502) from error
    try:
        request = get_request_for(session, caller, request_id, lock=True)
        replaced, push_kicked = set_meet_link(session, caller, request, meeting)
        is_published = request.stage == EventRequestStage.PUBLISHED
        session.commit()
    except Exception:
        session.rollback()
        # Nothing refers to the event any more; a stray one on the calendar would only confuse.
        drop_meeting(meeting.event_id)
        raise
    return request, FollowUps(
        drop_meet=[replaced] if replaced else [], calendar=[request.id], push=push_kicked, reset_cache=is_published
    )


def drop_meeting(event_id: str | None) -> None:
    """Delete a Google Meet calendar event that the confirmation no longer points at. Best effort."""
    if not event_id:
        return
    try:
        google_meet.delete_meeting(event_id)
    except Exception:
        logger.exception("Could not delete the Meet calendar event %s", event_id)


def sync_meeting(request_id: str, task_deliverable: dict, title: str, description: str | None) -> None:
    """After Logistics confirmed: move a generated link's calendar event to the confirmed times, best effort.

    Runs after the commit, outside any lock; the link works whatever the
    calendar says, so a failure is only logged.
    """
    confirmation = event_deliverables.LogisticsDeliverableV1.model_validate(task_deliverable)
    if not confirmation.meet_event_id or not (
        confirmation.dates and confirmation.daily_start_time and confirmation.daily_end_time
    ):
        return
    schedule = google_meet.Schedule(confirmation.dates, confirmation.daily_start_time, confirmation.daily_end_time)
    try:
        google_meet.update_meeting(confirmation.meet_event_id, title, description, schedule)
    except Exception:
        logger.exception(
            "Request %s: could not move the Meet calendar event %s", request_id, confirmation.meet_event_id
        )


def sync_meeting_presenter(request_id: str, meet_link: str | None, presenter_email: str | None) -> None:
    """After presenter_email is amended on a generated Meet room: update COHOST / presentRestriction, best effort."""
    meeting_code = google_meet.meeting_code_from_url(meet_link)
    if not meeting_code or not google_meet.config.meet_enabled:
        return
    cohosts = (presenter_email,) if presenter_email else ()
    try:
        google_meet.apply_settings(meeting_code, cohost_emails=cohosts)
    except Exception:
        logger.exception("Request %s: could not sync Meet room presenter for %s", request_id, meeting_code)


# Design can replace the poster from review onward, including after publish.
POSTER_STAGES = WORKING_STAGES | {EventRequestStage.READY, EventRequestStage.PUBLISHED}


def can_upload_poster(caller: Caller, request: EventRequests) -> bool:
    if request.stage not in POSTER_STAGES:
        return False
    task = get_task(request, PipelineTeam.DESIGN)
    if task is None or task.status == EventRequestTaskStatus.BRIEF:
        return False
    return caller.access.can(Perm.PIPELINE_DESIGN)


def check_poster_upload(session: Session, caller: Caller, request: EventRequests) -> None:
    """Refuse before anything is uploaded: Design, while the request is active or published."""
    if not can_upload_poster(caller, request):
        require_team(session, caller, PipelineTeam.DESIGN)
        raise PipelineConflict("cannot_upload_poster", f"The request is {request.stage.value}; its poster is final")


def set_poster(session: Session, caller: Caller, request: EventRequests, url: str) -> FollowUps:
    """Design's deliverable: the poster, already stored. Syncs the draft or live event immediately."""
    check_poster_upload(session, caller, request)
    task = get_task(request, PipelineTeam.DESIGN)
    replaced = (task.deliverable or {}).get("poster_url")  # type: ignore[union-attr]
    was_done_or_live = task.status == EventRequestTaskStatus.DONE or request.stage == EventRequestStage.PUBLISHED  # type: ignore[union-attr]
    history.record(
        session,
        PipelineHistoryAction.POSTER_UPLOADED,
        caller.member,
        request,
        {"poster_url": url, "replaced": replaced} if replaced else {"poster_url": url},
    )
    # The template, if any, stays: only the poster is replaced.
    task.deliverable = {**(task.deliverable or {}), "poster_url": url}  # type: ignore[union-attr]
    task.deliverable_version = event_deliverables.DELIVERABLE_VERSION  # type: ignore[union-attr]
    if request.stage == EventRequestStage.PUBLISHED:
        pipeline_event.sync_poster_to_published(session, request, caller.member, url)
    emails: list[PendingEmail | None] = []
    if replaced and was_done_or_live:
        payload = {"changes": [{"field": "poster", "from": "old", "to": "updated"}]}
        notifications.notify(session, request.department_id, request, PipelineNotificationKind.REQUEST_AMENDED, payload)
        emails.append(
            notifications.department_email(
                session,
                request.department_id,
                request,
                PipelineNotificationKind.REQUEST_AMENDED,
                caller.member,
                changes=payload["changes"],
            )
        )
        media_task = get_task(request, PipelineTeam.MEDIA)
        if media_task is not None and media_task.status != EventRequestTaskStatus.BRIEF:
            media_dept = team_queries.get_teams(session).get(PipelineTeam.MEDIA)
            if media_dept is not None:
                notifications.notify(
                    session, media_dept.id, request, PipelineNotificationKind.REQUEST_AMENDED, {"team": "media"}
                )
                emails.append(
                    notifications.department_email(
                        session,
                        media_dept.id,
                        request,
                        PipelineNotificationKind.REQUEST_AMENDED,
                        caller.member,
                        changes=payload["changes"],
                    )
                )
    notion.mark(session, request)
    _changed(session, request)
    session.flush()
    logger.info("Request %s: Design uploaded the poster %s", request.id, url)
    return FollowUps(
        emails=emails, notion=[request], calendar=[request.id], reset_cache=request.stage == EventRequestStage.PUBLISHED
    )


def can_upload_template(caller: Caller, request: EventRequests) -> bool:
    """Design hands over the presentation template while it has the request, until the event's last day."""
    if not can_upload_poster(caller, request):
        return False
    return request.end_date is None or clock.today() <= request.end_date


def check_template_upload(session: Session, caller: Caller, request: EventRequests) -> None:
    if not can_upload_template(caller, request):
        require_team(session, caller, PipelineTeam.DESIGN)
        raise PipelineConflict("cannot_upload_template", "The template can't change any more")


def set_template(
    session: Session, caller: Caller, request: EventRequests, url: str | None, name: str | None
) -> FollowUps:
    """Design's presentation template: a stored file (with its name) or a link; ``None`` removes it."""
    check_template_upload(session, caller, request)
    task = get_task(request, PipelineTeam.DESIGN)
    deliverable = dict(task.deliverable or {})  # type: ignore[union-attr]
    deliverable["template_url"] = url
    deliverable["template_name"] = name if url else None
    task.deliverable = deliverable  # type: ignore[union-attr]
    task.deliverable_version = event_deliverables.DELIVERABLE_VERSION  # type: ignore[union-attr]
    pipeline_kpi.sync_if_published(session, request, caller.member)
    _changed(session, request)
    session.flush()
    logger.info("Request %s: Design %s the template", request.id, "set" if url else "removed")
    return FollowUps(refresh_points_cache=request.stage == EventRequestStage.PUBLISHED)


def can_tick(caller: Caller, request: EventRequests, team: PipelineTeam) -> bool:
    return caller.access.can(TEAM_PERMS[team]) and pipeline_kpi.can_tick(request, team)


def tick(
    session: Session, caller: Caller, request: EventRequests, team: PipelineTeam, item: str, done: bool
) -> FollowUps:
    """The team ticks (or unticks) one of its extras; a published event's points follow."""
    require_team(session, caller, team)
    pipeline_kpi.set_tick(request, team, item, done, caller.member)
    pipeline_kpi.sync_if_published(session, request, caller.member)
    _changed(session, request)
    session.flush()
    logger.info("Request %s: %s %s '%s'", request.id, team.value, "ticked" if done else "unticked", item)
    return FollowUps(refresh_points_cache=request.stage == EventRequestStage.PUBLISHED)


def _apply_confirmation(
    session: Session, caller: Caller, request: EventRequests, task: EventRequestTasks
) -> PendingEmail | None:
    """Logistics confirms: keep what it confirmed, and move the request to the confirmed dates.

    Moving the dates follows the calendar's rules, like booking them; the
    requesting department is told. Call inside ``booking_lock``.
    """
    confirmation = event_deliverables.logistics_confirmation(request, task)
    assert confirmation is not None
    changes = event_deliverables.changes(event_deliverables.logistics_prefill(request, task.brief), confirmation)
    missing = event_deliverables.missing(PipelineTeam.LOGISTICS, confirmation, changes)
    if missing:
        raise IncompleteRequest(missing)
    check_official_eligibility(request.is_official, request.location_scope, confirmation.day_modes)
    assert confirmation.dates
    if not changes:
        # Nothing differs, so there is nothing to explain; a stale reason is not kept.
        confirmation.change_reason = None
    reason = confirmation.change_reason.strip() if confirmation.change_reason else None
    # Switching away from all online days clears any generated Meet link so the caller can drop its calendar event.
    if "online" not in (confirmation.day_modes or {}).values():
        confirmation.meet_link = None
        confirmation.meet_event_id = None
    task.deliverable = confirmation.model_dump(mode="json")
    task.deliverable_version = event_deliverables.DELIVERABLE_VERSION
    if not changes:
        return None

    old, new = request.dates, confirmation.dates
    payload: dict = {"changes": changes, "reason": reason}
    if old == new:
        kind = PipelineNotificationKind.CONFIRMATION_CHANGED
        logger.info("Request %s confirmed by Logistics with changes: %s", request.id, [c["field"] for c in changes])
    else:
        kind = PipelineNotificationKind.DATES_CHANGED
        check_bookable(session, caller, new, request.id)
        request.dates = new
        request.day_modes = {d.isoformat(): m for d, m in (confirmation.day_modes or {}).items()}
        move = booking_days.move_details(old, new)
        payload |= move
        history.record(session, PipelineHistoryAction.DATES_MOVED, caller.member, request, {**move, "reason": reason})
        logger.info("Request %s moved by Logistics: %s to %s", request.id, booking_days.iso(old), booking_days.iso(new))
    notifications.notify(session, request.department_id, request, kind, payload)
    return notifications.department_email(
        session, request.department_id, request, kind, caller.member, changes=changes, reason=reason
    )


def ready_to_announce(request: EventRequests) -> bool:
    """Whether Design and Logistics are both done. Media posts the poster in public, so the days and place must be sure."""
    return all(
        (task := get_task(request, team)) is not None and task.status == EventRequestTaskStatus.DONE
        for team in BRIEF_TEAMS
    )


def open_media(session: Session, caller: Caller, request: EventRequests) -> PendingEmail | None:
    """Media's turn, once Design and Logistics are both done. Its email, if this is what opened it."""
    if not ready_to_announce(request):
        return None
    media = ensure_task(session, request, PipelineTeam.MEDIA)
    if media.status != EventRequestTaskStatus.DONE and request.stage == EventRequestStage.IN_REVIEW:
        request.stage = EventRequestStage.MEDIA
    if media.status != EventRequestTaskStatus.BRIEF:
        return None
    media.status = EventRequestTaskStatus.OPEN
    media.opened_at = clock.now()
    return reach_team(session, caller, request, PipelineTeam.MEDIA, PipelineNotificationKind.MEDIA_RECEIVED)


def hold_media(request: EventRequests) -> None:
    """Design or Logistics went back to work before Media finished: the announcement waits for them again.

    A part Media finished and was asked to redo stays open: its posts are already out with the old details.
    """
    media = get_task(request, PipelineTeam.MEDIA)
    if media is not None and media.status == EventRequestTaskStatus.OPEN and media.reopened_at is None:
        media.status = EventRequestTaskStatus.BRIEF


def complete(session: Session, caller: Caller, request: EventRequests, team: PipelineTeam) -> FollowUps:
    """A team finishes its part. Design and Logistics done sends it to Media; all three done makes it ready.

    Design finishes once it has uploaded the poster; Media's shares must
    include WhatsApp and Telegram and be whole (a link is a link). The first
    finish decides whether the team was on time for its delivery points. Logistics finishes by
    confirming the event (``event_deliverables``); if it confirmed other dates,
    call this inside ``booking_lock``.
    """
    _require_open_task(session, caller, request, team)
    now = clock.now()
    task = get_task(request, team)
    old_meet_event_id = (
        (task.deliverable or {}).get("meet_event_id") if team == PipelineTeam.LOGISTICS and task is not None else None
    )
    emails: list[PendingEmail | None] = []
    if team == PipelineTeam.LOGISTICS:
        emails.append(_apply_confirmation(session, caller, request, task))  # type: ignore[arg-type]
    else:
        missing = event_deliverables.missing(team, task.deliverable)  # type: ignore[union-attr]
        if missing:
            raise IncompleteRequest(missing)
    task.status = EventRequestTaskStatus.DONE  # type: ignore[union-attr]
    task.done_at = now  # type: ignore[union-attr]
    task.done_by = caller.member.id  # type: ignore[union-attr]
    pipeline_kpi.record_first_finish(task, request)  # type: ignore[arg-type]
    task.reopened_at = None  # type: ignore[union-attr]
    task.last_change = None  # type: ignore[union-attr]
    done: dict = {"team": team.value}
    if team == PipelineTeam.LOGISTICS:
        # The history keeps what Logistics changed from the request, and why, next to its finishing.
        changes = event_deliverables.logistics_changes(request, task)
        if changes:
            done["changes"] = changes
            done["reason"] = (task.deliverable or {}).get("change_reason")  # type: ignore[union-attr]
    if team == PipelineTeam.MEDIA:
        done["platforms"] = (task.deliverable or {}).get("platforms", [])  # type: ignore[union-attr]
    history.record(session, PipelineHistoryAction.TASK_DONE, caller.member, request, done)
    notifications.notify(
        session, request.department_id, request, PipelineNotificationKind.TASK_DONE, {"team": team.value}
    )

    if request.stage == EventRequestStage.PUBLISHED:
        # Post-publish revision finished: sync updated Logistics confirmation/Design poster to the live event.
        if team == PipelineTeam.LOGISTICS:
            pipeline_event.sync_published(session, request, caller.member, set(pipeline_event.CONFIRMATION_PARTS))
        pipeline_kpi.sync_if_published(session, request, caller.member)
        # Published early, before Media had its turn: it still announces.
        emails.append(open_media(session, caller, request))
    else:
        emails.append(open_media(session, caller, request))
        if all(
            (t := get_task(request, team_)) is not None and t.status == EventRequestTaskStatus.DONE
            for team_ in ALL_TEAMS
        ):
            request.stage = EventRequestStage.READY
            notifications.notify(session, request.department_id, request, PipelineNotificationKind.READY_TO_PUBLISH)
            emails.append(
                notifications.department_email(
                    session, request.department_id, request, PipelineNotificationKind.READY_TO_PUBLISH, caller.member
                )
            )
    notion.mark(session, request)
    _changed(session, request)
    session.flush()
    logger.info("Request %s: %s done", request.id, team.value)
    drop_meet: list[str] = []
    meet_sync: list[tuple[str, dict, str, str | None]] = []
    is_logistics_published = False
    if team == PipelineTeam.LOGISTICS:
        new_meet_event_id = (task.deliverable or {}).get("meet_event_id") if task is not None else None
        if old_meet_event_id and old_meet_event_id != new_meet_event_id:
            drop_meet.append(old_meet_event_id)
        if task is not None and task.deliverable and new_meet_event_id:
            title, description = meet_title(request, task)
            meet_sync.append((request.id, dict(task.deliverable), title, description))
        is_logistics_published = request.stage == EventRequestStage.PUBLISHED
    return FollowUps(
        emails=emails,
        notion=[request],
        calendar=[request.id],
        meet_sync=meet_sync,
        drop_meet=drop_meet,
        push=is_logistics_published,
        reset_cache=is_logistics_published,
    )


def inbox(session: Session, caller: Caller, team: PipelineTeam | None) -> list[tuple[EventRequests, EventRequestTasks]]:
    """Open tasks for the teams the caller can act for (including post-publish revisions)."""
    teams = [t for t in ALL_TEAMS if (team is None or t == team) and caller.access.can(TEAM_PERMS[t])]
    if not teams:
        return []
    rows = session.execute(
        select(EventRequests, EventRequestTasks)
        .join(EventRequestTasks, EventRequestTasks.request_id == EventRequests.id)
        .where(
            EventRequestTasks.team.in_(teams),
            EventRequestTasks.status.in_([EventRequestTaskStatus.OPEN, EventRequestTaskStatus.RETURNED]),
            EventRequests.stage != EventRequestStage.CANCELLED,
        )
        .options(selectinload(EventRequests.department), selectinload(EventRequests.tasks))
        .order_by(EventRequestTasks.opened_at)
    ).all()
    return [(r, t) for r, t in rows]


# --------------------------------------------------------------------------- the event


def can_edit_event(caller: Caller, request: EventRequests) -> bool:
    """Anyone holding ``pipeline.edit_event_settings`` for the department sets the draft event's settings."""
    return caller.access.can(Perm.PIPELINE_EDIT_EVENT_SETTINGS, request.department_id) and pipeline_event.holds(request)


def save_event_settings(session: Session, caller: Caller, request: EventRequests, changes: dict) -> FollowUps:
    """Set the draft event's level and who sees its meeting link.

    Decision: saving draft event settings intentionally triggers no Notion,
    calendar, or cache sync. Neither ``level`` nor ``meeting_url_visibility``
    appears on Design's Notion card or Google Calendar, and the event is still
    an unpublished draft excluded from the Website cache.
    """
    caller.access.require(Perm.PIPELINE_EDIT_EVENT_SETTINGS, request.department_id)
    if not can_edit_event(caller, request):
        if request.event_id is None:
            raise PipelineConflict("no_event_yet", "The event is made when the request is submitted")
        raise PipelineConflict("event_not_editable", f"A {request.stage.value} request's event is set from /events")
    changed = pipeline_event.save_settings(session, caller.member, request, changes)
    if changed:
        history.record(session, PipelineHistoryAction.DETAILS_EDITED, caller.member, request, {"event": changed})
    session.flush()
    return FollowUps()


# --------------------------------------------------------------------------- publish

EARLY_PUBLISH_STAGES = {EventRequestStage.IN_REVIEW, EventRequestStage.RETURNED, EventRequestStage.MEDIA}


def can_publish_early(caller: Caller, request: EventRequests) -> bool:
    """Holders of ``pipeline.publish_early`` can publish before all three teams finish."""
    return caller.access.can(Perm.PIPELINE_PUBLISH_EARLY) and request.stage in EARLY_PUBLISH_STAGES


def can_publish(caller: Caller, request: EventRequests) -> bool:
    """Ready requests for the requesting department, or earlier for holders of ``pipeline.publish_early``."""
    if can_request_for(caller, request.department_id) and request.stage == EventRequestStage.READY:
        return True
    return can_publish_early(caller, request)


def publish(
    session: Session, caller: Caller, request: EventRequests, open_registration: bool = True
) -> tuple[int, FollowUps]:
    """Publish the request's event: the draft it has had since submit goes public, open, as it is.

    Everything on it came from the request and what the teams handed over
    (``pipeline_event``), plus the settings the department chose. Registration
    opens with it unless ``open_registration`` is false. The member who
    requested it is responsible for it.

    Any late penalty is taken off the department once, on a log of its own for
    the event, the way custom points are: the event's department log has a
    row per event day, so a discount on it would count once per day (bug #4).
    Returns the event id.
    """
    if not can_publish(caller, request):
        if request.stage in EARLY_PUBLISH_STAGES and not caller.access.can(Perm.PIPELINE_PUBLISH_EARLY):
            require_request_for(caller, request.department_id)
            raise PipelineConflict("not_ready", "Only a request every team has finished can be published")
        require_request_for(caller, request.department_id)
        raise PipelineConflict("not_ready", "Only a request every team has finished can be published")
    if request.start_date is None:
        raise PipelineConflict("no_dates", "This request has no dates")
    check_official_eligibility(request.is_official, request.location_scope, request.day_modes)
    if request.department_action_id is None or request.member_action_id is None:
        raise PipelineConflict("no_points_tier", "Pick the points tier in the request's details first")
    check_points_tier(session, request.department_action_id, request.member_action_id)
    early = request.stage != EventRequestStage.READY
    event = pipeline_event.publish(session, caller.member, request, open_registration)
    penalty = get_penalty(session, request)
    if penalty is not None and penalty.applied_bonus_grant_id is None and penalty.points > 0:
        from app.DB import bonuses as bonuses_queries
        from app.DB.schema import BonusRecipientType

        bonus = bonuses_queries.get_bonus_by_event_id(session, event.id)
        if bonus is None:
            bonus = bonuses_queries.create_bonus(
                session,
                title=event.name,
                semester_id=event.semester_id,
                given_at=event.start_datetime,
                is_public=True,
                event_id=event.id,
                created_by=caller.member.id,
            )
        penalty_grant = bonuses_queries.create_bonus_grant(
            session,
            bonus_id=bonus.id,
            recipient_type=BonusRecipientType.DEPARTMENT,
            points=-int(penalty.points),
            source_action_id=None,
            label_en="Late fix penalty",
            label_ar="خصم تأخير تعديل الفعالية",
        )
        bonuses_queries.set_grant_recipients(session, penalty_grant, [request.department_id])
        penalty.applied_bonus_grant_id = penalty_grant.id
    request.event_id = event.id
    # The teams' delivery points start counting now, on the event (app/services/pipeline_kpi.py).
    pipeline_kpi.sync_awards(session, request, event, caller.member)
    request.stage = EventRequestStage.PUBLISHED
    request.published_at = clock.now()
    request.published_by = caller.member.id
    publish_details: dict = {"event_id": event.id}
    if early:
        publish_details["early"] = True
    history.record(session, PipelineHistoryAction.PUBLISHED, caller.member, request, publish_details)
    notion.mark(session, request)
    _changed(session, request)
    session.flush()
    logger.info(
        "Request %s published as event %s by member %s (early=%s)", request.id, event.id, caller.member.id, early
    )
    return event.id, FollowUps(notion=[request], calendar=[request.id], reset_cache=True)

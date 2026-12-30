"""An event's days: how they are made, changed and found.

An event is on the days it stores (``event_days``), never on the dates between
its start and its end. Everything that asks "which day" or "how many days"
asks here.
"""

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.config import config
from app.DB.schema import Attendances, EventDays, Events
from app.exceptions import DayHasAttendance, EventDayNotFound, InvalidEventDays, SeparateDays

ONE_DAY = timedelta(days=1)


class DaySpan(NamedTuple):
    starts_at: datetime
    ends_at: datetime
    # The stored day this one replaces, whose attendance it keeps. None: a new day.
    id: str | None = None


# ---------------------------------------------------------------- making days


def from_span(start: datetime, end: datetime) -> list[DaySpan]:
    """The days of an event given only as a start and an end: one every 24 hours, each at the start time.

    18:00 Monday to 01:00 Tuesday is one day; 18:00 Monday to 20:00 Tuesday is two. An end before the
    start is a time past midnight when its clock time is earlier ("22:00 to 01:00" on one date), and the
    start itself otherwise.
    """
    if end < start:
        end = datetime.combine(start.date(), end.time())
        end = end + ONE_DAY if end < start else start
    count = (end - start).days + 1
    last = end - (count - 1) * ONE_DAY
    return [DaySpan(start + i * ONE_DAY, last + i * ONE_DAY) for i in range(count)]


def on_dates(dates: Sequence[date], start: datetime, end: datetime) -> list[DaySpan]:
    """A day on each date, all from ``start``'s clock time to ``end``'s, past midnight when the end is not later."""
    days = []
    for day in dates:
        starts, ends = datetime.combine(day, start.time()), datetime.combine(day, end.time())
        days.append(DaySpan(starts, ends if ends >= starts else ends + ONE_DAY))
    return days


def spans(event: Events) -> list[DaySpan]:
    return [DaySpan(day.starts_at, day.ends_at, day.id) for day in event.days]


def follow_each_other(days: Sequence[DaySpan]) -> bool:
    """Whether a start and an end say everything about these days: consecutive, at the same times."""
    made = from_span(days[0].starts_at, days[-1].ends_at)
    return [(day.starts_at, day.ends_at) for day in days] == [(day.starts_at, day.ends_at) for day in made]


def check(days: Sequence[DaySpan]) -> list[DaySpan]:
    """The days in order, or ``InvalidEventDays`` when an event cannot be on them."""
    if not days:
        raise InvalidEventDays("An event needs at least one day")
    ordered = sorted(days, key=lambda day: day.starts_at)
    if len({day.starts_at.date() for day in ordered}) != len(ordered):
        raise InvalidEventDays("An event has one day per date; two of these start on the same date")
    for day in ordered:
        if day.ends_at < day.starts_at:
            raise InvalidEventDays("A day ends before it starts. For an overnight day, the end is on the next date")
        if day.ends_at - day.starts_at >= ONE_DAY:
            raise InvalidEventDays("A day is shorter than 24 hours. Send one entry per day")
    return ordered


# ---------------------------------------------------------------- changing days


def planned(event: Events, start: datetime, end: datetime) -> list[DaySpan]:
    """The days an edit that sends only a start and an end asks for.

    Days that follow each other are made again from the new span. Days that do
    not (Sunday and Wednesday, or different times) can only move together:
    a start and an end cannot say more about them.
    """
    current = spans(event)
    if (start, end) == (event.start_datetime, event.end_datetime):
        return current
    if follow_each_other(current):
        return _keep_ids(current, from_span(start, end))
    moved = start - event.start_datetime
    if end - event.end_datetime != moved:
        raise SeparateDays()
    return [DaySpan(day.starts_at + moved, day.ends_at + moved, day.id) for day in current]


def planned_on_dates(event: Events, dates: Sequence[date], start: datetime, end: datetime) -> list[DaySpan]:
    """The days an events-pipeline request asks for: these dates, at these times.

    A request holds one pair of times (the first day's start, the last day's end), so a day the event is
    already on keeps its own times while that pair is still the event's.
    """
    current = spans(event)
    wanted = on_dates(dates, start, end)
    was = [day.starts_at.date() for day in current]
    if len({day - old for day, old in zip(dates, was)}) == 1 and len(dates) == len(was):
        # The whole event moved, or stayed: each day is the one in its place.
        ids = [day.id for day in current]
    else:
        by_date = {day.starts_at.date(): day.id for day in current}
        ids = [by_date.get(day) for day in dates]
        if len(dates) == len(was):
            # As many days on other dates: a day that left is the one that came, with its attendance.
            left = iter([day.id for day in current if day.id not in ids])
            ids = [day_id or next(left) for day_id in ids]
    if (start.time(), end.time()) == (event.start_datetime.time(), event.end_datetime.time()):
        own = {day.id: day for day in current}
        wanted = [_on(own[i], day.starts_at.date()) if i in own else day for day, i in zip(wanted, ids, strict=True)]
    return [day._replace(id=day_id) for day, day_id in zip(wanted, ids, strict=True)]


def _on(day: DaySpan, wanted: date) -> DaySpan:
    """The same day on another date."""
    moved = wanted - day.starts_at.date()
    return DaySpan(day.starts_at + moved, day.ends_at + moved, day.id)


def _keep_ids(current: Sequence[DaySpan], wanted: Sequence[DaySpan]) -> list[DaySpan]:
    """Say which stored day each wanted day is: by place when the event moved, by date when it grew or shrank."""
    if len(current) == len(wanted):
        ids: list[str | None] = [day.id for day in current]
    else:
        by_date = {day.starts_at.date(): day.id for day in current}
        ids = [by_date.get(day.starts_at.date()) for day in wanted]
    return [day._replace(id=day_id) for day, day_id in zip(wanted, ids, strict=True)]


def replace(session: Session, event: Events, wanted: Sequence[DaySpan]) -> None:
    """Make these the event's days. A day keeps its attendance when its time or date changes.

    Refuses to remove a day someone attended (``DayHasAttendance``).
    """
    wanted = check(wanted)
    stored = {day.id: day for day in event.days}
    kept = [day.id for day in wanted if day.id is not None]
    if len(set(kept)) != len(kept):
        raise InvalidEventDays("The same day id is sent twice")
    for day_id in kept:
        if day_id not in stored:
            raise EventDayNotFound(day_id)

    removed = [day for day in event.days if day.id not in kept]
    if removed:
        attended = session.scalar(
            select(func.count()).select_from(Attendances).where(Attendances.event_day_id.in_([d.id for d in removed]))
        )
        if attended:
            raise DayHasAttendance(attended, [day.starts_at.date() for day in removed])
        for day in removed:
            event.days.remove(day)
        session.flush()

    # One day per date is a unique key, so a day moves only once its new date is free
    # (Monday and Tuesday becoming Tuesday and Wednesday: Tuesday moves first).
    waiting = [day for day in wanted if day.id is not None]
    while waiting:
        taken = {row.id: row.starts_at.date() for row in stored.values() if row.id in kept}
        free = [day for day in waiting if day.starts_at.date() not in {d for i, d in taken.items() if i != day.id}]
        if not free:
            raise InvalidEventDays("Two days cannot swap dates in one edit")
        for day in free[:1]:
            row = stored[day.id or ""]
            row.starts_at, row.ends_at = day.starts_at, day.ends_at
            session.flush()
            waiting.remove(day)

    event.days.extend(EventDays(starts_at=day.starts_at, ends_at=day.ends_at) for day in wanted if day.id is None)
    session.flush()
    event.days.sort(key=lambda day: day.starts_at)


def lock(session: Session, event_id: int) -> Events | None:
    """The event and its days as they are now, held until commit. Decide what an edit changes after this."""
    event = session.scalar(
        select(Events).where(Events.id == event_id).with_for_update().execution_options(populate_existing=True)
    )
    if event is not None:
        # Locked too: a plain read would answer from this transaction's earlier snapshot.
        days = session.scalars(
            select(EventDays)
            .where(EventDays.event_id == event_id)
            .order_by(EventDays.starts_at)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
        set_committed_value(event, "days", list(days))
    return event


# ---------------------------------------------------------------- finding a day


def at(event: Events, now: datetime) -> EventDays | None:
    """The day a check-in at ``now`` counts for, or None when it is on none of them.

    The day running now. Otherwise, in the early hours (before 06:00), the day
    of the evening before, unless today's day starts in those hours itself;
    otherwise the day on today's date.
    """
    for day in event.days:
        if day.starts_at <= now <= day.ends_at:
            return day
    by_date = {day.starts_at.date(): day for day in event.days}
    today, yesterday = by_date.get(now.date()), by_date.get((now - ONE_DAY).date())
    threshold = config.ATTENDANCE_EARLY_HOURS_THRESHOLD
    if now.hour < threshold and yesterday and not (today and today.starts_at.hour < threshold):
        return yesterday
    return today


def by_id(event: Events, day_id: str) -> EventDays:
    day = next((day for day in event.days if day.id == day_id), None)
    if day is None:
        raise EventDayNotFound(day_id)
    return day


def by_calendar_number(event: Events, number: int) -> EventDays | None:
    """How shipped iOS builds name a day: the Nth calendar date counted from the first day.

    The same as "the Nth day" while days follow each other. On separate days
    the dates between have numbers too, and no day.
    """
    wanted = event.days[0].starts_at.date() + (number - 1) * ONE_DAY
    return next((day for day in event.days if day.starts_at.date() == wanted), None)


def calendar_number(event: Events, day: EventDays) -> int:
    return (day.starts_at.date() - event.days[0].starts_at.date()).days + 1

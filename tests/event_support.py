"""Events with days, prices and attendance, built straight in the database."""

from datetime import datetime

from app.DB import event_days
from app.DB.schema import AttendanceMethod, Attendances, EventDays, EventPoints, EventPointsRecipient, Events


def days(start: datetime, end: datetime) -> list[EventDays]:
    """``Events(days=days(start, end))``: a day every 24 hours, as an event saved with only a start and an end."""
    return [EventDays(starts_at=day.starts_at, ends_at=day.ends_at) for day in event_days.from_span(start, end)]


def pay(session, event: Events, action, *, adjustment: int = 0, points: int | None = None) -> EventPoints:
    """What a day of the event pays each attendee."""
    row = EventPoints(
        event_id=event.id,
        recipient=EventPointsRecipient.ATTENDEE,
        action_id=action.id,
        base_points=action.points if points is None else points,
        adjustment=adjustment,
    )
    session.add(row)
    session.flush()
    return row


def pay_department(session, event: Events, action, department_id: int, *, adjustment: int = 0) -> EventPoints:
    """What a day of the event pays the department that runs it."""
    event.department_id = department_id
    row = EventPoints(
        event_id=event.id,
        recipient=EventPointsRecipient.DEPARTMENT,
        action_id=action.id,
        base_points=action.points,
        adjustment=adjustment,
    )
    session.add(row)
    session.flush()
    return row


def attend(
    session,
    event: Events,
    member_id: int,
    day: int = 1,
    *,
    method: AttendanceMethod | None = AttendanceMethod.QR,
    recorded_at: datetime | None = None,
) -> Attendances:
    """The member attended the event's Nth day."""
    row = Attendances(event_day_id=event.days[day - 1].id, member_id=member_id, method=method, recorded_at=recorded_at)
    session.add(row)
    session.flush()
    return row

"""What a day of an event pays (``event_points``). The totals are calculated in app/DB/points.py."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.DB.schema import Actions, EventPoints, EventPointsRecipient
from app.exceptions import ActionNotFound


def get(session: Session, event_id: int, recipient: EventPointsRecipient) -> EventPoints | None:
    return session.get(EventPoints, (event_id, recipient))


def set_action(session: Session, event_id: int, recipient: EventPointsRecipient, action_id: int) -> EventPoints:
    """Pay this recipient for this action, at the points it is worth now (GDG-25).

    Setting the same action again keeps the old points, so re-saving an old
    event never pulls in points that changed after it happened. The event's own
    adjustment stays either way.
    """
    row = get(session, event_id, recipient)
    if row is not None and row.action_id == action_id:
        return row
    action = session.scalar(select(Actions).where(Actions.id == action_id))
    if action is None:
        raise ActionNotFound(action_id)
    if row is None:
        row = EventPoints(event_id=event_id, recipient=recipient, adjustment=0)
        session.add(row)
    row.action_id = action.id
    row.base_points = action.points
    session.flush()
    return row


def attendance_points(session: Session, event_id: int) -> int | None:
    """What attending one day is worth. None when the event pays attendees nothing."""
    row = get(session, event_id, EventPointsRecipient.ATTENDEE)
    return row.total if row is not None else None

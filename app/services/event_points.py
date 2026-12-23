"""What an event pays its attendees and its department, with the totals its days make of it."""

from sqlalchemy.orm import Session

from app.DB import event_points as queries
from app.DB.schema import EventPoints, EventPointsRecipient, Events
from app.exceptions import DataIntegrityError
from app.routers.models import EventPointsResponse, EventRolePoints


def rates(session: Session, event: Events) -> tuple[EventPoints, EventPoints]:
    """(what an attendee gets for a day, what the department gets)."""
    student = queries.get(session, event.id, EventPointsRecipient.ATTENDEE)
    department = queries.get(session, event.id, EventPointsRecipient.DEPARTMENT)
    if student is None or department is None or event.department_id is None:
        raise DataIntegrityError("Event must pay both its attendees and a department")
    return student, department


def snapshot(session: Session, event: Events) -> EventPointsResponse:
    student, department = rates(session, event)
    days = len(event.days)

    def role(row: EventPoints) -> EventRolePoints:
        return EventRolePoints(
            default_points=row.base_points,
            adjustment=row.adjustment,
            points_per_award=row.total,
            award_count=days,
            event_total=row.total * days,
        )

    assert event.department_id is not None
    return EventPointsResponse(student=role(student), department=role(department), department_id=event.department_id)

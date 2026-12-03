"""Student and department adjustments on a full event's two shared logs."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.DB import logs as log_queries
from app.DB.schema import Actions, Events, Logs
from app.exceptions import DataIntegrityError
from app.routers.models import EventPointsResponse, EventRolePoints


def point_logs(session: Session, event: Events) -> tuple[Logs, Logs]:
    if event.location_type in ("none", "hidden"):
        raise HTTPException(status_code=400, detail="Use the custom event points flow for this event")
    student, department = [], []
    for log in log_queries.get_logs_by_event_id(session, event.id):
        target = department if log_queries.get_department_id_from_log(session, log.id) is not None else student
        target.append(log)
    if len(student) != 1 or len(department) != 1:
        raise DataIntegrityError("Event must have one student log and one department log")
    return student[0], department[0]


def snapshot(session: Session, event: Events) -> EventPointsResponse:
    student, department = point_logs(session, event)

    def role(log: Logs, count: int) -> EventRolePoints:
        base = session.scalar(select(Actions.points).where(Actions.id == log.action_id))
        if base is None:
            raise DataIntegrityError("Event log has no action")
        total = log_queries.get_log_points(session, log.id)
        return EventRolePoints(
            default_points=base,
            adjustment=total - base,
            points_per_award=total,
            award_count=count,
            event_total=total * count,
        )

    department_id = log_queries.get_department_id_from_log(session, department.id)
    assert department_id is not None
    return EventPointsResponse(
        student=role(student, (event.end_datetime - event.start_datetime).days + 1),
        department=role(department, log_queries.get_department_logs_count(session, department.id)),
        department_id=department_id,
    )

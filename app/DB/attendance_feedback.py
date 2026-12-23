"""Database queries and mutations for member feedback on event attendance (GDG-26)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.DB.schema import AttendanceFeedback, Logs, Members, MembersLogs


def has_member_attended_event(session: Session, event_id: int, member_id: int) -> bool:
    row = session.scalar(
        select(MembersLogs.id)
        .join(Logs, Logs.id == MembersLogs.log_id)
        .where(Logs.event_id == event_id, MembersLogs.member_id == member_id)
        .limit(1)
    )
    return row is not None


def get_member_feedback(session: Session, event_id: int, member_id: int) -> AttendanceFeedback | None:
    return session.scalar(
        select(AttendanceFeedback).where(
            AttendanceFeedback.event_id == event_id, AttendanceFeedback.member_id == member_id
        )
    )


def upsert_member_feedback(
    session: Session, event_id: int, member_id: int, rating: int, comment: str | None
) -> AttendanceFeedback:
    cleaned = comment.strip() if comment and comment.strip() else None
    existing = get_member_feedback(session, event_id, member_id)
    if existing is not None:
        existing.rating = rating
        existing.comment = cleaned
        session.flush()
        return existing

    feedback = AttendanceFeedback(event_id=event_id, member_id=member_id, rating=rating, comment=cleaned)
    session.add(feedback)
    session.flush()
    return feedback


def list_event_feedback(session: Session, event_id: int) -> list[dict]:
    rows = session.execute(
        select(
            AttendanceFeedback.id,
            AttendanceFeedback.event_id,
            AttendanceFeedback.member_id,
            Members.name.label("member_name"),
            AttendanceFeedback.rating,
            AttendanceFeedback.comment,
            AttendanceFeedback.created_at,
            AttendanceFeedback.updated_at,
        )
        .join(Members, Members.id == AttendanceFeedback.member_id)
        .where(AttendanceFeedback.event_id == event_id)
        .order_by(AttendanceFeedback.updated_at.desc(), AttendanceFeedback.id.desc())
    ).all()
    return [dict(row._mapping) for row in rows]

"""Database queries and mutations for point requests (GDG-36)."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.DB.schema import BonusRecipientType, PointRequestRecipients, PointRequests, PointRequestStatus


def _base_query():
    return select(PointRequests).options(
        selectinload(PointRequests.requester),
        selectinload(PointRequests.reviewer),
        selectinload(PointRequests.recipients),
    )


def get_point_request_by_id(session: Session, request_id: str, *, for_update: bool = False) -> PointRequests | None:
    if not request_id.isascii():
        return None
    stmt = _base_query().where(PointRequests.id == request_id).execution_options(populate_existing=True)
    if for_update:
        stmt = stmt.with_for_update()
    return session.scalar(stmt)


def list_point_requests(
    session: Session,
    *,
    status: PointRequestStatus | None = None,
    semester_id: str | None = None,
    requested_by: int | None = None,
) -> list[PointRequests]:
    stmt = _base_query()
    if status is not None:
        stmt = stmt.where(PointRequests.status == status)
    if semester_id is not None:
        stmt = stmt.where(PointRequests.semester_id == semester_id)
    if requested_by is not None:
        stmt = stmt.where(PointRequests.requested_by == requested_by)
    stmt = stmt.order_by(PointRequests.created_at.desc(), PointRequests.id.desc())
    return list(session.scalars(stmt).all())


def create_point_request(
    session: Session,
    *,
    title: str,
    reason: str | None,
    recipient_type: BonusRecipientType,
    points: int,
    source_action_id: int | None,
    label_en: str | None,
    label_ar: str | None,
    event_id: int | None,
    semester_id: str,
    given_at: datetime,
    is_public: bool,
    requested_by: int,
    recipient_ids: list[int],
) -> PointRequests:
    req = PointRequests(
        title=title,
        reason=reason,
        recipient_type=recipient_type,
        points=points,
        source_action_id=source_action_id,
        label_en=label_en,
        label_ar=label_ar,
        event_id=event_id,
        semester_id=semester_id,
        given_at=given_at,
        is_public=1 if is_public else 0,
        status=PointRequestStatus.PENDING,
        requested_by=requested_by,
    )
    session.add(req)
    session.flush()

    for rid in dict.fromkeys(recipient_ids):
        session.add(
            PointRequestRecipients(
                request_id=req.id,
                member_id=rid if recipient_type == BonusRecipientType.MEMBER else None,
                department_id=rid if recipient_type == BonusRecipientType.DEPARTMENT else None,
            )
        )
    session.flush()
    return req


def delete_point_request(session: Session, req: PointRequests) -> None:
    session.delete(req)
    session.flush()

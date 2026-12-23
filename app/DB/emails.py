from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.DB.schema import EmailLogs, EmailLogsEmailType, Members


def get_email_address_usage(session: Session, days: int, address: str) -> int:
    cutoff = datetime.now() - timedelta(days=days)
    stmt = select(func.coalesce(func.sum(EmailLogs.recipient_count), 0)).where(
        EmailLogs.from_address == address, EmailLogs.sent_at >= cutoff
    )
    result = session.scalar(stmt)
    return int(result or 0)


def get_members_who_received_certificate(session: Session, event_id: int):
    stmt = (
        select(Members.id, Members.name, Members.email)
        .join(EmailLogs, EmailLogs.member_id == Members.id)
        .where(EmailLogs.event_id == event_id, EmailLogs.email_type == EmailLogsEmailType.EVENT_CERTIFICATE)
    )
    return session.execute(stmt).mappings().all()


def get_event_certificate_email_log(session: Session, event_id: int, after_id: int = 0, limit: int = 100):
    stmt = (
        select(
            EmailLogs.id,
            Members.name.label("member_name"),
            Members.email.label("member_email"),
            EmailLogs.sent_at,
            EmailLogs.from_address,
        )
        .join(Members, EmailLogs.member_id == Members.id)
        .where(EmailLogs.event_id == event_id, EmailLogs.email_type == EmailLogsEmailType.EVENT_CERTIFICATE)
        .order_by(EmailLogs.sent_at.desc())
        .limit(limit)
    )
    if after_id > 0:
        stmt = stmt.where(EmailLogs.id > after_id)
    return session.execute(stmt).mappings().all()


def create_email_log(
    session: Session,
    *,
    job_id: int | None = None,
    sent_by: int,
    from_address: str,
    email_type: EmailLogsEmailType,
    member_id: Optional[int] = None,
    event_id: Optional[int] = None,
    recipient_count: int = 1,
    data: Optional[dict] = None,
) -> EmailLogs:
    log = EmailLogs(
        job_id=job_id,
        member_id=member_id,
        event_id=event_id,
        from_address=from_address,
        sent_at=datetime.now(),
        sent_by=sent_by,
        recipient_count=recipient_count,
        email_type=email_type,
        data=data,
    )
    session.add(log)
    session.flush()
    return log


def get_email_usage_by_type(session: Session, days: int = 1) -> dict[str, int]:
    cutoff = datetime.now() - timedelta(days=days)
    stmt = (
        select(EmailLogs.email_type, func.coalesce(func.sum(EmailLogs.recipient_count), 0))
        .where(EmailLogs.sent_at >= cutoff)
        .group_by(EmailLogs.email_type)
    )
    rows = session.execute(stmt).all()
    return {row[0].value: row[1] for row in rows}

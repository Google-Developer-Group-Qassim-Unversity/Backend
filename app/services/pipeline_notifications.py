"""Telling departments what happened to a request: dashboard notifications and emails.

- ``notify`` writes a notification row for one department. Everyone who acts
  for that department sees it; each person marks their own read.
- ``department_email`` prepares the email for a department. Every current
  member of the department is a recipient, permission or not. Every kind
  is worded in ``pipeline_email`` and laid out by ``system_email``.

Staging and local development never reach the department: every send
there goes to whoever clicked instead (``app/services/email_redirect.py``).

Emails are sent after the transition commits, as one ``email_jobs`` row each,
through the same blast endpoint and job tracker as the other emails. A failed
email never undoes the step that sent it; it is recorded on its job.
"""

import logging
from dataclasses import dataclass, field

from fastapi import BackgroundTasks
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.config import config
from app.DB import club_structure as club_queries
from app.DB import email_jobs as job_queries
from app.DB import pipeline_teams as team_queries
from app.DB import emails as email_queries
from app.DB.schema import (
    EmailJobsType,
    EmailLogsEmailType,
    EmailProvider,
    EventRequests,
    EventRequestStage,
    Members,
    PipelineNotificationKind,
    PipelineNotificationReads,
    PipelineNotifications,
    PipelineTeam,
)
from app.semesters import current_semester
from app.services import pipeline_email
from app.services.email_capacity import get_from_address
from app.services.email_gateway import call_blast_api
from app.services.job_tracker import EMAIL_JOB_QUERIES, job_boundary

logger = logging.getLogger(__name__)


def notify(
    session: Session,
    department_id: int,
    request: EventRequests,
    kind: PipelineNotificationKind,
    payload: dict | None = None,
) -> PipelineNotifications:
    notification = PipelineNotifications(
        department_id=department_id, request_id=request.id, kind=kind, payload=payload or {}
    )
    session.add(notification)
    session.flush()
    return notification


def department_members(session: Session, department_id: int) -> list[Members]:
    """Everyone in the department's current roster, once each, whatever their role."""
    semester = current_semester(session)
    if semester is None:
        return []
    people: dict[int, Members] = {}
    for row in club_queries.get_memberships(session, semester.id, department_id):
        people.setdefault(row.member_id, row.member)
    return list(people.values())


@dataclass
class PendingEmail:
    """An email ready to send once the transition that caused it has committed."""

    emails: list[str]
    subject: str
    html: str
    sent_by_id: int
    data: dict = field(default_factory=dict)
    # False when nobody clicked: the sweep attributes its emails to whoever
    # booked the event, a real member, not to someone testing the app.
    clicked: bool = True


def _content(
    request: EventRequests,
    kind: PipelineNotificationKind,
    department_name: str,
    note: str | None,
    changes: list[dict] | None,
    reason: str | None,
    by: str | None,
    team: PipelineTeam | None,
) -> pipeline_email.Content:
    return pipeline_email.Content(
        kind=kind,
        title=request.title or f"#{request.id}",
        requester=request.department.ar_name if request.department else "",
        recipient=department_name,
        dates=tuple(request.dates or ()),
        link=f"{config.ADMIN_APP_URL}/pipeline/requests/{request.id}",
        note=note,
        changes=tuple(changes or ()),
        reason=reason,
        by=by,
        cancelled=request.stage == EventRequestStage.CANCELLED,
        team=team,
    )


def department_email(
    session: Session,
    department_id: int,
    request: EventRequests,
    kind: PipelineNotificationKind,
    triggered_by: Members,
    note: str | None = None,
    changes: list[dict] | None = None,
    reason: str | None = None,
) -> PendingEmail | None:
    """The email for every current member of ``department_id``, sent on ``triggered_by``'s behalf.

    ``changes`` and ``reason`` are what Logistics confirmed differently, or what an
    amendment changed, and why. The wording lives in ``pipeline_email``.
    """
    departments = team_queries.get_departments(session, {department_id})
    department = departments[0] if departments else None
    department_name = (department.ar_name or department.name) if department else str(department_id)
    members = [m for m in department_members(session, department_id) if m.email]
    # The sweep sends hold expiries on the booker's behalf, but nobody did anything.
    unprompted = (PipelineNotificationKind.HOLD_EXPIRED, PipelineNotificationKind.HOLD_ENDING)
    by = None if kind in unprompted else triggered_by.name
    team = next((t for t, d in team_queries.get_teams(session).items() if d.id == department_id), None)
    content = _content(request, kind, department_name, note, changes, reason, by, team)
    subject = pipeline_email.subject(content)
    body = pipeline_email.render(content)
    data = {"pipeline": {"request_id": request.id, "kind": kind.value, "department_id": department_id}}

    emails = [m.email for m in members if m.email]
    if not emails:
        return None
    return PendingEmail(emails=emails, subject=subject, html=body, sent_by_id=triggered_by.id, data=data)


async def send_pipeline_email_job(pending: PendingEmail, job_id: int | None = None) -> None:
    with job_boundary(job_id, EMAIL_JOB_QUERIES) as (tracker, session):
        from_address = get_from_address()
        try:
            await call_blast_api(
                pending.emails,
                pending.subject,
                pending.html,
                EmailProvider.GOOGLE,
                from_address,
                None,
                [],
                on_behalf_of=pending.sent_by_id if pending.clicked else None,
            )
        except Exception as exc:
            tracker.failure(f"{type(exc).__name__}: {exc}", pending.emails)
            raise
        email_queries.create_email_log(
            session,
            job_id=job_id,
            sent_by=pending.sent_by_id,
            from_address=from_address.value,
            email_type=EmailLogsEmailType.TEAM_NOTIFICATION,
            recipient_count=len(pending.emails),
            data={
                "subject": pending.subject,
                "html_content": pending.html,
                "recipients": pending.emails,
                **pending.data,
            },
        )
        session.commit()
        tracker.success(len(pending.emails))


def send_after_commit(session: Session, background_tasks: BackgroundTasks, pending: list[PendingEmail | None]) -> None:
    """Queue the emails of a transition that has already committed.

    Nothing here may undo that transition, so a failure to queue is logged
    rather than raised: the step happened, only its email did not.
    """
    for email in pending:
        if email is None:
            continue
        try:
            job = job_queries.create_job(
                session,
                EmailJobsType.TEAM_NOTIFICATION,
                email.sent_by_id,
                total=len(email.emails),
                subject=email.subject,
            )
            session.commit()
            background_tasks.add_task(send_pipeline_email_job, email, job.id)
        except Exception:
            session.rollback()
            logger.exception("Could not queue a pipeline email (%s)", email.subject)


def list_for(
    session: Session,
    department_ids: set[int] | None,
    member_id: int,
    unread_only: bool,
    limit: int,
    offset: int,
    *,
    with_details: bool = False,
):
    """``with_details`` also loads each one's department and request, for showing them."""
    read_ids = select(PipelineNotificationReads.notification_id).where(PipelineNotificationReads.member_id == member_id)
    statement = select(PipelineNotifications)
    if department_ids is not None:
        statement = statement.where(PipelineNotifications.department_id.in_(department_ids))
    unread = statement.where(PipelineNotifications.id.not_in(read_ids))
    if unread_only:
        statement = unread
    total = session.scalar(select(func.count()).select_from(statement.subquery())) or 0
    unread_count = session.scalar(select(func.count()).select_from(unread.subquery())) or 0
    details = (
        [selectinload(PipelineNotifications.department), selectinload(PipelineNotifications.request)]
        if with_details
        else []
    )
    rows = session.scalars(
        statement.options(*details)
        .order_by(PipelineNotifications.created_at.desc(), PipelineNotifications.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    read = set(
        session.scalars(read_ids.where(PipelineNotificationReads.notification_id.in_([r.id for r in rows]))).all()
    )
    return total, unread_count, rows, read


def mark_read(session: Session, member_id: int, notification_ids: list[str]) -> int:
    if not notification_ids:
        return 0
    already = set(
        session.scalars(
            select(PipelineNotificationReads.notification_id).where(
                PipelineNotificationReads.member_id == member_id,
                PipelineNotificationReads.notification_id.in_(notification_ids),
            )
        ).all()
    )
    new = [n for n in notification_ids if n not in already]
    for notification_id in new:
        session.add(PipelineNotificationReads(notification_id=notification_id, member_id=member_id))
    session.flush()
    return len(new)

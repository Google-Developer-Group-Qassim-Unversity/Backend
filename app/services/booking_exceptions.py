"""Asking for days a department can't book itself: inside the lockout, or closed.

Whoever holds ``pipeline.answer_exceptions`` (Logistics' leaders and VPs, by default)
answers. Approving a closed day reopens it first, which takes ``pipeline.bans``.
Approving books the days as an ordinary draft in the asker's name, so everything
after it is the usual pipeline. Days another event holds can't be asked for.
"""

import logging
from collections.abc import Sequence
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import config
from app.DB import event_pipeline as queries
from app.DB import pipeline_teams as team_queries
from app.DB.schema import BookingExceptions, BookingExceptionStatus, Departments, Members, PipelineTeam
from app.exceptions import NotFound, PipelineConflict
from app.services import event_pipeline as pipeline
from app.services import event_pipeline_clock as clock
from app.services import pipeline_email, system_email
from app.services import pipeline_notifications as notifications
from app.services.event_follow_ups import FollowUps
from app.services.permissions.catalogue import Perm
from app.services.permissions.dependencies import Caller
from app.services.pipeline_notifications import PendingEmail
from app.services.system_email import Fact, Note, SystemEmail

logger = logging.getLogger(__name__)

# What a list shows once answered.
LIST_LIMIT = 100


def list_for(session: Session, caller: Caller, pending: bool) -> Sequence[BookingExceptions]:
    statement = select(BookingExceptions).options(
        selectinload(BookingExceptions.department),
        selectinload(BookingExceptions.requester),
        selectinload(BookingExceptions.answerer),
    )
    if not caller.access.can(Perm.PIPELINE_ANSWER_EXCEPTIONS):
        departments = caller.access.departments_for(Perm.PIPELINE_REQUEST)
        if departments is not None:
            statement = statement.where(BookingExceptions.department_id.in_(departments))
    if pending:
        statement = statement.where(BookingExceptions.status == BookingExceptionStatus.PENDING)
    return session.scalars(
        statement.order_by(BookingExceptions.requested_at.desc(), BookingExceptions.id.desc()).limit(LIST_LIMIT)
    ).all()


def _get(session: Session, exception_id: str) -> BookingExceptions:
    item = session.scalar(select(BookingExceptions).where(BookingExceptions.id == exception_id).with_for_update())
    if item is None:
        raise NotFound("Exception", exception_id)
    return item


def _require_pending(item: BookingExceptions) -> None:
    if item.status != BookingExceptionStatus.PENDING:
        raise PipelineConflict("already_answered", f"This was already {item.status.value}")


def _check_free(session: Session, department_id: int, start: date, end: date) -> None:
    if start < clock.today():
        raise PipelineConflict("day_passed", "These days have passed", 422)
    pipeline.check_one_live_hold(session, department_id)
    if pipeline.overlapping(session, start, end, lock=True):
        raise PipelineConflict("day_taken", "One of these days is already taken")


def ask(
    session: Session, caller: Caller, department_id: int, start: date, end: date, reason: str
) -> tuple[BookingExceptions, FollowUps]:
    """Call inside ``booking_lock``."""
    pipeline.require_request_for(caller, department_id)
    if session.get(Departments, department_id) is None:
        raise NotFound("Department", department_id)
    pipeline.check_range(start, end, pipeline.MAX_BOOKING_DAYS)
    _check_free(session, department_id, start, end)
    if start >= pipeline.first_bookable_day() and not queries.get_bans(session, start, end):
        raise PipelineConflict("day_bookable", "These days can be booked without asking")
    waiting = session.scalar(
        select(BookingExceptions.id).where(
            BookingExceptions.department_id == department_id, BookingExceptions.status == BookingExceptionStatus.PENDING
        )
    )
    if waiting is not None:
        raise PipelineConflict("exception_pending", "Your department is already waiting for an answer")
    item = BookingExceptions(
        department_id=department_id,
        start_date=start,
        end_date=end,
        reason=reason.strip(),
        status=BookingExceptionStatus.PENDING,
        requested_by=caller.member.id,
        requested_at=clock.now(),
    )
    session.add(item)
    session.flush()
    logger.info("Exception %s: department %s asks for %s..%s", item.id, department_id, start, end)
    logistics = team_queries.get_teams(session).get(PipelineTeam.LOGISTICS)
    email = _email(session, item, logistics.id, caller.member) if logistics else None
    return item, FollowUps(emails=[email])


def answer(
    session: Session, caller: Caller, exception_id: str, approve: bool, note: str | None
) -> tuple[BookingExceptions, FollowUps]:
    """Call inside ``booking_lock``."""
    caller.access.require(Perm.PIPELINE_ANSWER_EXCEPTIONS)
    item = _get(session, exception_id)
    _require_pending(item)
    calendar: list[str] = []
    if approve:
        _check_free(session, item.department_id, item.start_date, item.end_date)
        closed = pipeline.closed_days(session, item.start_date, item.end_date)
        if closed:
            pipeline.unban(session, caller, closed)
        request = pipeline.hold(
            session, caller.member, item.department_id, item.start_date, item.end_date, requested_by=item.requested_by
        )
        item.request_id = request.id
        calendar.append(request.id)
    item.status = BookingExceptionStatus.APPROVED if approve else BookingExceptionStatus.DECLINED
    item.answered_by = caller.member.id
    item.answered_at = clock.now()
    item.answer = (note or "").strip() or None
    session.flush()
    session.refresh(item)
    logger.info("Exception %s %s by member %s", item.id, item.status.value, caller.member.id)
    return item, FollowUps(emails=[_email(session, item, item.department_id, caller.member)], calendar=calendar)


def withdraw(session: Session, caller: Caller, exception_id: str) -> BookingExceptions:
    item = _get(session, exception_id)
    pipeline.require_request_for(caller, item.department_id)
    _require_pending(item)
    item.status = BookingExceptionStatus.WITHDRAWN
    session.flush()
    return item


def _email(session: Session, item: BookingExceptions, department_id: int, by: Members) -> PendingEmail | None:
    """To whoever answers while it waits, then to the department that asked."""
    emails = [m.email for m in notifications.department_members(session, department_id) if m.email]
    if not emails:
        return None
    recipient = session.get_one(Departments, department_id)
    asking = pipeline_email.department(item.department.ar_name)
    dates = pipeline_email.date_range(item.start_date, item.end_date)
    link = f"{config.ADMIN_APP_URL}/pipeline"
    if item.status == BookingExceptionStatus.PENDING:
        art, heading, ask_line = "new", f"{asking} يطلب استثناء", "وافقوا أو اعتذروا من صفحة أيام الحجز."
        button, english = "شوف الطلب", "A department is asking for a late or closed day. Approve or decline it."
        link = f"{link}/days"
        said = item.reason
    elif item.status == BookingExceptionStatus.APPROVED:
        art, heading, ask_line = "ready", "انقبل طلب الاستثناء", "التواريخ محجوزة لكم 24 ساعة. كمّلوا الطلب وأرسلوه."
        button, english = "كمّل الطلب", "Your exception was approved. The dates are held for 24 hours."
        link = f"{link}/requests/{item.request_id}"
        said = item.answer
    else:
        art, heading, ask_line = "cancelled", "ما انقبل طلب الاستثناء", "اختاروا يوم ثاني من التقويم."
        button, english = "افتح التقويم", "Your exception was declined. Pick another day."
        said = item.answer
    html = system_email.render(
        SystemEmail(
            art=art,
            title=dates,
            heading=heading,
            ask=ask_line,
            button=button,
            link=link,
            recipient=pipeline_email.department(recipient.ar_name),
            facts=(Fact("التاريخ", dates, pipeline_email.weekdays(item.start_date, item.end_date)),),
            note=Note(by.name, said) if said else None,
            by=by.name,
            english=english,
        )
    )
    return PendingEmail(
        emails=emails,
        subject=f"{heading} · {dates}",
        html=html,
        sent_by_id=by.id,
        data={"booking_exception": {"id": item.id, "status": item.status.value, "department_id": department_id}},
    )

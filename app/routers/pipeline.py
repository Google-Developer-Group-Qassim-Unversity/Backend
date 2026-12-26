"""The events pipeline: from booking a date to a published event."""

import logging
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Query, status

from app import booking_days
from app.DB import pipeline_teams as team_queries
from app.DB.schema import BookingExceptions, BookingExceptionStatus, PipelineTeam
from app.dependencies import DB
from app.exceptions import DepartmentForbidden, PipelineConflict

from app.routers.pipeline_requests import person, picked, summary
from app.routers.pipeline_models import (
    ActingDepartment,
    BanDaysRequest,
    BanResult,
    BlockedBy,
    BlockResult,
    EditBlockRequest,
    CalendarDayRequest,
    CalendarDayResponse,
    CalendarResponse,
    InboxItem,
    NotificationItem,
    NotificationRequest,
    OverlapEntry,
    OverlapResponse,
    PaginatedNotifications,
    PersonRef,
    UnbanDaysRequest,
    PipelineDepartment,
    PipelineMeResponse,
    PipelineRules,
    AnswerExceptionRequest,
    AskExceptionRequest,
    BookingExceptionResponse,
    PipelineTeamEntry,
    SweepResponse,
)
from app.services import event_pipeline as pipeline_service
from app.services import event_pipeline_clock as clock
from app.services import pipeline_notifications as notifications
from app.services import booking_exceptions
from app.services import pipeline_calendar
from app.services.event_follow_ups import finish
from app.services import pipeline_sweep
from app.services import pipeline_notion as notion
from app.services.permissions.catalogue import OFFICER_ROLES
from app.services.permissions.dependencies import Caller, CurrentCaller
from app.services.permissions.catalogue import Perm
from app.services.permissions.guards import Require, Staff, SuperAdmin

logger = logging.getLogger(__name__)

# Staff only. Each route then checks the pipeline permissions it needs, here or in the service.
router = APIRouter(prefix="/pipeline", tags=["events pipeline"], dependencies=[Depends(Staff)])


def _require_access(caller: Caller) -> None:
    if not pipeline_service.has_pipeline_access(caller):
        raise DepartmentForbidden(0, "use the pipeline for any")


def _team_entries(session) -> list[PipelineTeamEntry]:
    teams = team_queries.get_teams(session)
    return [
        PipelineTeamEntry(team=team, department=PipelineDepartment.model_validate(teams[team]))
        for team in PipelineTeam
        if team in teams
    ]


@router.get("/me", status_code=status.HTTP_200_OK, response_model=PipelineMeResponse)
def get_pipeline_me(session: DB, caller: CurrentCaller):
    """Which departments the caller can act for, and which department is which team."""
    teams = _team_entries(session)
    teams_by_department: dict[int, list[PipelineTeam]] = {}
    for entry in teams:
        teams_by_department.setdefault(entry.department.id, []).append(entry.team)

    ids = pipeline_service.visible_department_ids(session, caller)
    departments = team_queries.get_departments(session, ids) if ids is None or ids else []
    return PipelineMeResponse(
        member_id=caller.member.id,
        name=caller.member.name,
        is_super_admin=caller.access.is_super_admin,
        has_access=pipeline_service.has_pipeline_access(caller),
        departments=[
            ActingDepartment(
                **PipelineDepartment.model_validate(department).model_dump(),
                is_officer=bool(caller.access.roles.get(department.id, frozenset()) & OFFICER_ROLES),
                teams=teams_by_department.get(department.id, []),
            )
            for department in departments
        ],
        teams=teams,
        own_department_ids=sorted(pipeline_service.own_department_ids(caller)),
        own_teams=pipeline_service.own_teams(caller),
        rules=PipelineRules(
            lockout_days=pipeline_service.LOCKOUT_DAYS,
            max_booking_days=pipeline_service.MAX_BOOKING_DAYS,
            hold_hours=int(pipeline_service.HOLD.total_seconds() // 3600),
            hold_warning_hours=int(pipeline_service.HOLD_WARNING.total_seconds() // 3600),
            return_window_days=pipeline_service.RETURN_WINDOW.days,
            fix_hours=int(pipeline_service.FIX_WINDOW.total_seconds() // 3600),
        ),
    )


@router.get("/calendar", status_code=status.HTTP_200_OK, response_model=CalendarResponse)
def get_pipeline_calendar(
    session: DB,
    caller: CurrentCaller,
    start: Annotated[date, Query(alias="from")],
    end: Annotated[date, Query(alias="to")],
):
    """One entry per day from ``from`` to ``to`` (at most 120 days), with its status."""
    _require_access(caller)
    days = pipeline_service.calendar(session, start, end)
    return CalendarResponse(
        today=clock.today(),
        first_bookable_date=pipeline_service.first_bookable_day(),
        days=[
            CalendarDayResponse(
                date=d.date,
                status=d.status.value,
                reason=d.block.reason if d.block else None,
                block_id=d.block.id if d.block else None,
                blocked_by=BlockedBy(member_id=d.block.blocker.id, name=d.block.blocker.name) if d.block else None,
                blocked_at=d.block.created_at if d.block else None,
                requests=[
                    CalendarDayRequest(
                        id=r.id,
                        department=PipelineDepartment.model_validate(r.department),
                        title=r.title,
                        stage=r.stage,
                    )
                    for r in d.requests
                ],
            )
            for d in days
        ],
    )


@router.get(
    "/overlaps",
    status_code=status.HTTP_200_OK,
    response_model=OverlapResponse,
    dependencies=[Depends(Require(Perm.PIPELINE_OVERRIDE_BOOKINGS))],
)
def get_pipeline_overlaps(
    session: DB,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
    dates: Annotated[list[date] | None, Query(max_length=366, description="The exact days, one each")] = None,
    ignore: Annotated[str | None, Query(description="The request being re-dated, which never bumps itself")] = None,
):
    """The requests a super admin would bump by booking ``dates`` (or ``from``..``to``), and who each email goes to."""
    if dates:
        days = booking_days.ordered(dates)
    elif start and end:
        pipeline_service.check_range(start, end)
        days = booking_days.between(start, end)
    else:
        raise PipelineConflict("no_days", "Pick at least one day", 422)
    return OverlapResponse(
        requests=[
            OverlapEntry(
                request=summary(request),
                recipients=[
                    PersonRef(member_id=m.id, name=m.name)
                    for m in notifications.department_members(session, request.department_id)
                    if m.email
                ],
            )
            for request in pipeline_service.overlapping(session, days, ignore)
        ]
    )


@router.put(
    "/calendar/bans",
    status_code=status.HTTP_200_OK,
    response_model=BlockResult,
    dependencies=[Depends(Require(Perm.PIPELINE_BANS))],
)
def ban_pipeline_days(body: BanDaysRequest, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks):
    """Logistics closes days to bookings as one block, with the reason. A day already closed moves to it."""
    with pipeline_service.booking_lock(session):
        block, undated = pipeline_service.ban(session, caller, body.dates, body.reason)
        result = BlockResult(block_id=block.id, count=len(block.days))
        session.commit()
    for request in undated:
        notion.sync_after_commit(background_tasks, request)
        pipeline_calendar.sync_after_commit(background_tasks, request.id)
    return result


@router.delete(
    "/calendar/bans",
    status_code=status.HTTP_200_OK,
    response_model=BanResult,
    dependencies=[Depends(Require(Perm.PIPELINE_BANS))],
)
def unban_pipeline_days(body: UnbanDaysRequest, session: DB, caller: CurrentCaller):
    """Logistics reopens single days, whatever block they are in. Requests that lost a day do not get it back."""
    removed = pipeline_service.unban(session, caller, body.dates)
    session.commit()
    return BanResult(count=removed)


@router.patch(
    "/calendar/blocks/{block_id}",
    status_code=status.HTTP_200_OK,
    response_model=BlockResult,
    dependencies=[Depends(Require(Perm.PIPELINE_BANS))],
)
def edit_pipeline_block(block_id: str, body: EditBlockRequest, session: DB, caller: CurrentCaller):
    """Change why a block's days are closed."""
    block = pipeline_service.get_block(session, block_id)
    pipeline_service.edit_block(session, caller, block, body.reason)
    result = BlockResult(block_id=block.id, count=len(block.days))
    session.commit()
    return result


@router.delete(
    "/calendar/blocks/{block_id}",
    status_code=status.HTTP_200_OK,
    response_model=BlockResult,
    dependencies=[Depends(Require(Perm.PIPELINE_BANS))],
)
def remove_pipeline_block(block_id: str, session: DB, caller: CurrentCaller):
    """Reopen every day of a block that is not in the past."""
    block = pipeline_service.get_block(session, block_id)
    removed = pipeline_service.remove_block(session, caller, block)
    session.commit()
    return BlockResult(block_id=block_id, count=removed)


def _exception(caller: Caller, item: BookingExceptions) -> BookingExceptionResponse:
    pending = item.status == BookingExceptionStatus.PENDING
    return BookingExceptionResponse(
        id=item.id,
        department=PipelineDepartment.model_validate(item.department),
        dates=item.dates,
        start_date=item.dates[0],
        end_date=item.dates[-1],
        reason=item.reason,
        status=item.status,
        requested_by=PersonRef(member_id=item.requester.id, name=item.requester.name),
        requested_at=item.requested_at,
        answered_by=person(item.answerer),
        answered_at=item.answered_at,
        answer=item.answer,
        request_id=item.request_id,
        can_answer=pending and caller.access.can(Perm.PIPELINE_ANSWER_EXCEPTIONS),
        can_withdraw=pending and pipeline_service.can_request_for(caller, item.department_id),
    )


@router.get("/exceptions", status_code=status.HTTP_200_OK, response_model=list[BookingExceptionResponse])
def list_booking_exceptions(session: DB, caller: CurrentCaller, pending: Annotated[bool, Query()] = False):
    """Requests for late or closed days, newest first: all of them for whoever answers, else the caller's departments'."""
    return [_exception(caller, item) for item in booking_exceptions.list_for(session, caller, pending)]


@router.post("/exceptions", status_code=status.HTTP_201_CREATED, response_model=BookingExceptionResponse)
def ask_booking_exception(
    body: AskExceptionRequest, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks
):
    """Ask for days the department can't book itself, with the reason."""
    with pipeline_service.booking_lock(session):
        item, follow_ups = booking_exceptions.ask(session, caller, body.department_id, picked(body), body.reason)
        session.commit()
    finish(session, background_tasks, follow_ups, commit=False)
    return _exception(caller, item)


@router.post(
    "/exceptions/{exception_id}/answer",
    status_code=status.HTTP_200_OK,
    response_model=BookingExceptionResponse,
    dependencies=[Depends(Require(Perm.PIPELINE_ANSWER_EXCEPTIONS))],
)
def answer_booking_exception(
    exception_id: str,
    body: AnswerExceptionRequest,
    session: DB,
    caller: CurrentCaller,
    background_tasks: BackgroundTasks,
):
    """Approve, which holds the days for the department, or decline."""
    with pipeline_service.booking_lock(session):
        item, follow_ups = booking_exceptions.answer(session, caller, exception_id, body.approve, body.note)
        session.commit()
    finish(session, background_tasks, follow_ups, commit=False)
    return _exception(caller, item)


@router.post(
    "/exceptions/{exception_id}/withdraw", status_code=status.HTTP_200_OK, response_model=BookingExceptionResponse
)
def withdraw_booking_exception(exception_id: str, session: DB, caller: CurrentCaller):
    """The department no longer needs the days."""
    item = booking_exceptions.withdraw(session, caller, exception_id)
    session.commit()
    return _exception(caller, item)


NotificationScope = Literal["mine", "club"]


def _notified_departments(session, caller: Caller, scope: NotificationScope) -> set[int] | None:
    if scope == "club":
        return pipeline_service.visible_department_ids(session, caller)
    return pipeline_service.notified_department_ids(session, caller)


@router.get("/notifications", status_code=status.HTTP_200_OK, response_model=PaginatedNotifications)
def list_pipeline_notifications(
    session: DB,
    caller: CurrentCaller,
    unread: Annotated[bool, Query()] = False,
    scope: Annotated[NotificationScope, Query()] = "mine",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    """The caller's notifications, newest first. Read state is per person.

    ``mine`` is what concerns the caller's own departments and teams. For a super
    admin that is far less than everything they can see; ``club`` is every
    department they can see, for when they want the whole picture.
    """
    _require_access(caller)
    total, unread_count, rows, read = notifications.list_for(
        session,
        _notified_departments(session, caller, scope),
        caller.member.id,
        unread,
        page_size,
        (page - 1) * page_size,
        with_details=True,
    )
    return PaginatedNotifications(
        items=[
            NotificationItem(
                id=n.id,
                kind=n.kind,
                department=PipelineDepartment.model_validate(n.department),
                request=NotificationRequest(id=n.request.id, title=n.request.title, stage=n.request.stage),
                payload=n.payload,
                created_at=n.created_at,
                read=n.id in read,
            )
            for n in rows
        ],
        total=total,
        unread=unread_count,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


@router.post("/notifications/{notification_id}/read", status_code=status.HTTP_200_OK, response_model=BanResult)
def read_pipeline_notification(notification_id: str, session: DB, caller: CurrentCaller):
    _require_access(caller)
    _, _, rows, _ = notifications.list_for(
        session, _notified_departments(session, caller, "club"), caller.member.id, True, 1000, 0
    )
    count = notifications.mark_read(session, caller.member.id, [n.id for n in rows if n.id == notification_id])
    session.commit()
    return BanResult(count=count)


@router.post("/notifications/read-all", status_code=status.HTTP_200_OK, response_model=BanResult)
def read_all_pipeline_notifications(
    session: DB, caller: CurrentCaller, scope: Annotated[NotificationScope, Query()] = "mine"
):
    _require_access(caller)
    _, _, rows, _ = notifications.list_for(
        session, _notified_departments(session, caller, scope), caller.member.id, True, 1000, 0
    )
    count = notifications.mark_read(session, caller.member.id, [n.id for n in rows])
    session.commit()
    return BanResult(count=count)


@router.post("/sweep", status_code=status.HTTP_200_OK, response_model=SweepResponse, dependencies=[Depends(SuperAdmin)])
def run_pipeline_sweep(background_tasks: BackgroundTasks):
    """Run the timed chores now instead of waiting for the next tick. Safe to repeat."""
    result = pipeline_sweep.sweep_once()
    if result is None:
        return SweepResponse(ran=False)
    background_tasks.add_task(pipeline_sweep.send_emails, result)
    return SweepResponse(ran=True, **result.counts())


@router.get("/inbox", status_code=status.HTTP_200_OK, response_model=list[InboxItem])
def get_pipeline_inbox(session: DB, caller: CurrentCaller, team: Annotated[PipelineTeam | None, Query()] = None):
    """Requests waiting on the caller's team(s), oldest first."""
    _require_access(caller)
    return [
        InboxItem(request=summary(request), team=task.team, status=task.status, opened_at=task.opened_at)
        for request, task in pipeline_service.inbox(session, caller, team)
    ]

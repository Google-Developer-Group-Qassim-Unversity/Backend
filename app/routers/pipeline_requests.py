"""Event requests: book dates, fill in the event, and move it along the pipeline."""

import logging
from typing import Annotated, Literal

import uuid

from sqlalchemy.orm import object_session
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Response, UploadFile, status

from app.DB import event_pipeline as queries
from app.DB.schema import (
    EventRequests,
    EventRequestStage,
    EventRequestTasks,
    EventRequestTaskStatus,
    Members,
    PipelineTeam,
)
from app.clients import R2Client
from app.config import config
from app.dependencies import DB
from app.exceptions import PipelineConflict
from app.routers.upload import get_extension

from app.leaderboard_cache import (
    refresh_attendance_points_cache,
    reset_leaderboard_cache,
    reset_leaderboard_cache_best_effort,
)
from app.routers.pipeline_models import (
    AmendRequest,
    EventSettingsRequest,
    PublishRequest,
    ReopenTaskRequest,
    RequestEvent,
    BookRequest,
    EventDetails,
    EventRequestDetail,
    EventRequestSummary,
    HistoryItem,
    KpiItem,
    KpiTeam,
    PenaltyResponse,
    RequestKpi,
    TaskExtra,
    TickRequest,
    RequestActions,
    ReturnRequest,
    PaginatedEventRequests,
    PersonRef,
    PipelineDepartment,
    RedateRequest,
    SaveBriefRequest,
    SaveDeliverableRequest,
    TaskResponse,
    TaskState,
    UpdateDetailsRequest,
)
from app.routers.responses import DetailResponse
from app.services import event_briefs
from app.services import event_deliverables
from app.services import event_pipeline as service
from app.services import event_pipeline_clock as clock
from app.services import event_qr
from app.services import google_meet
from app.services import pipeline_amendment
from app.services import pipeline_calendar
from app.services import pipeline_event
from app.services import pipeline_history
from app.services import pipeline_kpi
from app.services import pipeline_notifications as notifications
from app.services import pipeline_notion as notion
from app.services.pipeline_notifications import PendingEmail
from app.services.permissions.dependencies import Caller, CurrentCaller
from app.services.permissions.catalogue import Perm
from app.services.permissions.guards import Require, Staff
from app.services.push import delivery as push_delivery

logger = logging.getLogger(__name__)


# Staff only. Each route then checks the pipeline permissions it needs in the service.
router = APIRouter(prefix="/pipeline/requests", tags=["events pipeline"], dependencies=[Depends(Staff)])


def summary(request: EventRequests) -> EventRequestSummary:
    return EventRequestSummary(
        id=request.id,
        department=PipelineDepartment.model_validate(request.department),
        stage=request.stage,
        title=request.title,
        start_date=request.start_date,
        end_date=request.end_date,
        hold_expires_at=request.hold_expires_at,
        undated_reason=request.undated_reason,
        requested_at=request.requested_at,
        published_at=request.published_at,
        task_states=[
            TaskState(team=task.team, status=task.status, opened_at=task.opened_at, done_at=task.done_at)
            for task in sorted(request.tasks, key=lambda task: service.ALL_TEAMS.index(task.team))
        ],
    )


def _penalty(session, request: EventRequests) -> PenaltyResponse | None:
    penalty = service.get_penalty(session, request)
    if penalty is None:
        return None
    return PenaltyResponse(
        late_days=penalty.late_days, points=penalty.points, applied=penalty.applied_bonus_grant_id is not None
    )


def _actions(session, caller: Caller, request: EventRequests) -> RequestActions:
    requester = service.can_request_for(caller, request.department_id)
    return RequestActions(
        can_submit=requester and request.stage == EventRequestStage.DRAFT,
        can_return=service.can_return(session, caller, request),
        can_resubmit=requester and request.stage == EventRequestStage.RETURNED,
        complete=[t for t in service.ALL_TEAMS if service.can_complete(session, caller, request, t)],
        can_publish=service.can_publish(caller, request),
        can_upload_poster=service.can_upload_poster(caller, request),
        can_generate_meet=service.can_generate_meet(session, caller, request),
        can_cancel=service.can_cancel(caller, request),
        can_delete=service.can_delete(caller, request),
        can_edit_event=service.can_edit_event(caller, request),
        can_amend=pipeline_amendment.can_amend(caller, request),
        can_edit_submitted=pipeline_amendment.can_edit_submitted(caller, request),
        can_redate=pipeline_amendment.can_redate(caller, request),
        can_override_lockout=caller.access.can(Perm.PIPELINE_OVERRIDE_LOCKOUT),
        can_override_bookings=caller.access.can(Perm.PIPELINE_OVERRIDE_BOOKINGS),
        can_edit_confirmation=pipeline_amendment.can_edit_confirmation(caller, request),
        can_reopen_tasks=pipeline_amendment.can_reopen_tasks(caller, request),
        can_edit_published=pipeline_amendment.can_edit_published(caller, request),
        can_publish_early=service.can_publish_early(caller, request),
        can_upload_template=service.can_upload_template(caller, request),
        can_tick=[t for t in service.ALL_TEAMS if service.can_tick(caller, request, t)],
    )


def _kpi(caller: Caller, request: EventRequests) -> RequestKpi | None:
    """Each team's delivery points, for whoever holds ``kpi.view``."""
    if not caller.access.can(Perm.KPI_VIEW):
        return None
    return RequestKpi(
        teams=[
            KpiTeam(
                team=t.team,
                earned=t.earned,
                max=t.max,
                items=[KpiItem(item=i.id, points=i.points, kind=i.kind, state=state) for i, state in t.items],
            )
            for t in pipeline_kpi.breakdown(request)
        ],
        locks_on=pipeline_kpi.lock_date(request),
        counted=request.stage == EventRequestStage.PUBLISHED,
    )


def _extras(request: EventRequests, task: EventRequestTasks) -> list[TaskExtra]:
    """What the team ticks on the request, if it has the request; items that don't apply are left out."""
    if task.status == EventRequestTaskStatus.BRIEF:
        return []
    ticked = pipeline_kpi.ticks(task)
    result = []
    for item in pipeline_kpi.tickable(task.team):
        if not pipeline_kpi.applies(item, request):
            continue
        tick = ticked.get(item.id)
        opens, closes = pipeline_kpi.tick_window(item, request)
        result.append(
            TaskExtra(
                item=item.id,
                done=tick is not None,
                done_by=_tick_person(request, task, tick),
                done_at=tick["at"] if tick else None,
                opens_on=opens,
                closes_on=closes,
            )
        )
    return result


def _tick_person(request: EventRequests, task: EventRequestTasks, tick: dict | None) -> PersonRef | None:
    if not tick:
        return None
    member = object_session(task).get(Members, tick["by"])  # type: ignore[union-attr]
    return person(member)


def request_event(session, request: EventRequests) -> RequestEvent | None:
    event = pipeline_event.get_event(session, request)
    if event is None:
        return None
    return RequestEvent(
        id=event.id,
        status=event.status.value,
        name=event.name,
        description=event.description,
        location_type=event.location_type.value,
        location=event.location,
        start_datetime=event.start_datetime,
        end_datetime=event.end_datetime,
        image_url=event.image_url,
        meeting_url=event.meeting_url,
        is_official=bool(event.is_official),
        public_url=event_qr.event_public_url(event.id),
        **pipeline_event.settings(session, event),
    )


def person(member: Members | None) -> PersonRef | None:
    return PersonRef(member_id=member.id, name=member.name) if member else None


def task_response(request: EventRequests, task: EventRequestTasks, caller: Caller | None = None) -> TaskResponse:
    deliverable = event_deliverables.shown_deliverable(request, task)
    reached = task.status != EventRequestTaskStatus.BRIEF
    changes = event_deliverables.logistics_changes(request, task) if task.team == PipelineTeam.LOGISTICS else []
    # Why the card is missing is for whoever can fix it (the token, the board).
    show_error = caller is not None and caller.access.is_super_admin
    return TaskResponse(
        team=task.team,
        status=task.status,
        brief=task.brief,
        brief_version=task.brief_version,
        deliverable=deliverable,
        deliverable_missing=event_deliverables.missing(task.team, deliverable, changes)
        if reached and task.team in event_deliverables.DELIVERABLE_MODELS
        else [],
        confirmation_changes=[c["field"] for c in changes],
        opened_at=task.opened_at,
        done_at=task.done_at,
        done_by=person(task.done_by_member),
        reopened_at=task.reopened_at,
        last_change=task.last_change,
        notion_url=task.notion_page_url,
        notion_pending=bool(task.notion_sync_pending) and config.notion_enabled,
        notion_error=task.notion_error if show_error else None,
        extras=_extras(request, task),
    )


def detail(session, caller: Caller, request: EventRequests) -> EventRequestDetail:
    session.refresh(request)
    return EventRequestDetail(
        **summary(request).model_dump(),
        requested_by=PersonRef(member_id=request.requester.id, name=request.requester.name),
        submitted_by=person(request.submitter),
        returned_by=person(request.returner),
        published_by=person(request.publisher),
        cancelled_at=request.cancelled_at,
        cancelled_by=person(request.canceller),
        details=EventDetails(
            title=request.title,
            description=request.description,
            event_type=request.event_type,
            presenter_name=request.presenter_name,
            presenter_email=request.presenter_email,
            day_modes=request.day_modes,
            daily_start_time=request.daily_start_time,
            daily_end_time=request.daily_end_time,
            is_official=None if request.is_official is None else bool(request.is_official),
            location_scope=request.location_scope,
            audience=request.audience,
            registration=request.registration,
            expected_accepted=request.expected_accepted,
            help_needed=request.help_needed,
            department_action_id=request.department_action_id,
            member_action_id=request.member_action_id,
        ),
        partners=[PipelineDepartment.model_validate(p.department) for p in request.partners],
        within_official_hours=service.within_official_hours(request),
        submitted_at=request.submitted_at,
        updated_at=request.updated_at,
        event_id=request.event_id,
        event_url=event_qr.event_public_url(request.event_id) if request.event_id is not None else None,
        event=request_event(session, request),
        can_edit=service.can_edit(caller, request),
        tasks=[task_response(request, task, caller) for task in request.tasks],
        missing=event_briefs.missing_fields(request)
        if request.stage in (EventRequestStage.DRAFT, EventRequestStage.RETURNED)
        else [],
        returned_at=request.returned_at,
        return_count=request.return_count,
        return_notes=request.return_notes,
        return_due_at=request.return_due_at,
        return_deadline=service.return_deadline(request),
        penalty=_penalty(session, request),
        actions=_actions(session, caller, request),
        history=[
            HistoryItem(action=row.action, at=row.at, actor=person(row.actor), details=row.details)
            for row in pipeline_history.for_request(session, request.id)
        ],
        now=clock.now(),
        kpi=_kpi(caller, request),
    )


@router.post("", status_code=status.HTTP_201_CREATED, response_model=EventRequestDetail)
def book_event_request(body: BookRequest, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks):
    """Book a date range: a new draft that holds those days for 24 hours.

    A super admin may book over other requests, saying in ``bumps`` what happens to each.
    """
    with service.booking_lock(session):
        request, bumped, emails = service.book(
            session, caller, body.department_id, body.start_date, body.end_date, body.bumps
        )
        session.commit()
    _after_bumps(session, background_tasks, bumped, emails)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    return detail(session, caller, request)


def _after_bumps(
    session, background_tasks: BackgroundTasks, bumped: list[EventRequests], emails: list[PendingEmail | None]
) -> None:
    notifications.send_after_commit(session, background_tasks, emails)
    for request in bumped:
        notion.sync_after_commit(background_tasks, request)
        pipeline_calendar.sync_after_commit(background_tasks, request.id)


@router.get("", status_code=status.HTTP_200_OK, response_model=PaginatedEventRequests)
def list_event_requests(
    session: DB,
    caller: CurrentCaller,
    department_id: Annotated[list[int] | None, Query()] = None,
    stage: Annotated[EventRequestStage | None, Query()] = None,
    state: Annotated[Literal["active", "past"] | None, Query()] = None,
    team: Annotated[PipelineTeam | None, Query()] = None,
    team_status: Annotated[list[EventRequestTaskStatus] | None, Query()] = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    """The requests of the departments the caller acts for (every department for a super admin).

    - ``department_id`` (repeatable) narrows it to those departments; the caller must request for each.
    - ``state``: ``active`` is everything still moving, ``past`` what was published or cancelled.
    - ``team`` is a team's desk instead: every request that reached that team, whichever
      department asked, for whoever works that team. ``team_status`` narrows it to the
      team's parts in those states (``open``, ``returned``, ``done``).
    """
    if team is not None:
        service.require_team(session, caller, team)
        visible = None
        statuses = [s for s in (team_status or []) if s != EventRequestTaskStatus.BRIEF] or [
            EventRequestTaskStatus.OPEN,
            EventRequestTaskStatus.RETURNED,
            EventRequestTaskStatus.DONE,
        ]
    else:
        visible = service.visible_department_ids(session, caller)
        statuses = None
    if department_id:
        if visible is not None:
            from app.exceptions import DepartmentForbidden

            for d in department_id:
                if d not in visible:
                    raise DepartmentForbidden(d)
        visible = set(department_id)
    total, rows = queries.list_requests(
        session, visible, stage, page_size, (page - 1) * page_size, state=state, team=team, team_statuses=statuses
    )
    return PaginatedEventRequests(
        items=[summary(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


@router.get("/{request_id}", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def get_event_request(request_id: str, session: DB, caller: CurrentCaller):
    return detail(session, caller, service.get_request_for(session, caller, request_id))


@router.put("/{request_id}/dates", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def redate_event_request(
    request_id: str, body: RedateRequest, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks
):
    """New dates for a request; a draft gets a fresh 24-hour hold."""
    with service.booking_lock(session):
        request = service.get_request_for(session, caller, request_id, lock=True)
        old_dates = (request.start_date, request.end_date)
        bumped, emails = service.redate(session, caller, request, body.start_date, body.end_date, body.bumps)
        session.commit()
    _after_bumps(session, background_tasks, bumped, emails)
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    if old_dates != (request.start_date, request.end_date):
        logistics = service.get_task(request, PipelineTeam.LOGISTICS)
        if logistics is not None and logistics.deliverable and logistics.deliverable.get("meet_event_id"):
            title, description = service.meet_title(request, logistics)
            background_tasks.add_task(service.sync_meeting, request.id, dict(logistics.deliverable), title, description)
    return detail(session, caller, request)


@router.post("/{request_id}/amend", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def amend_event_request(
    request_id: str, body: AmendRequest, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks
):
    """Amend any subset of a submitted or published request's facts in one atomic step.

    Updates the request, Logistics' confirmation, the draft or live event, the
    booking calendar, Google Calendar, Notion, and reopens or notifies affected
    teams.
    """
    payload = body.model_dump(exclude_unset=True)
    needs_lock = "start_date" in payload or "end_date" in payload
    if needs_lock:
        with service.booking_lock(session):
            request = service.get_request_for(session, caller, request_id, lock=True)
            result = pipeline_amendment.amend(session, caller, request, payload)
            session.commit()
    else:
        request = service.get_request_for(session, caller, request_id, lock=True)
        result = pipeline_amendment.amend(session, caller, request, payload)
        session.commit()

    notifications.send_after_commit(session, background_tasks, result.emails)
    for other in result.bumped:
        notion.sync_after_commit(background_tasks, other)
        pipeline_calendar.sync_after_commit(background_tasks, other.id)
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    if result.meet_sync is not None:
        background_tasks.add_task(service.sync_meeting, *result.meet_sync)
    if result.meet_room_sync is not None:
        background_tasks.add_task(service.sync_meeting_presenter, *result.meet_room_sync)
    if result.dropped_meet_event_id:
        background_tasks.add_task(service.drop_meeting, result.dropped_meet_event_id)
    if result.push_kicked:
        background_tasks.add_task(push_delivery.kick)
    if result.cache_reset:
        reset_leaderboard_cache_best_effort()
    if result.points_cache_refresh:
        refresh_attendance_points_cache()
    return detail(session, caller, request)


@router.post("/{request_id}/tasks/{team}/reopen", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def reopen_event_request_task(
    request_id: str,
    team: PipelineTeam,
    body: ReopenTaskRequest,
    session: DB,
    caller: CurrentCaller,
    background_tasks: BackgroundTasks,
):
    """Reopen a finished team's task without wiping its deliverable."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    emails = pipeline_amendment.reopen_task(session, caller, request, team, body.reason)
    session.commit()
    notifications.send_after_commit(session, background_tasks, emails)
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    return detail(session, caller, request)


@router.put("/{request_id}/details", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def update_event_request_details(
    request_id: str, body: UpdateDetailsRequest, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks
):
    """Save any of the event details; only the fields sent change."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    service.update_details(session, caller, request, body.model_dump(exclude_unset=True))
    session.commit()
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    return detail(session, caller, request)


@router.put("/{request_id}/event", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def update_event_request_event(request_id: str, body: EventSettingsRequest, session: DB, caller: CurrentCaller):
    """Set the draft event's own settings: its level and who sees the meeting link.

    Everything else on the event comes from the request and the teams. Only the fields sent change.
    """
    request = service.get_request_for(session, caller, request_id, lock=True)
    service.save_event_settings(session, caller, request, body.model_dump(exclude_unset=True))
    session.commit()
    return detail(session, caller, request)


@router.post("/{request_id}/cancel", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def cancel_event_request(request_id: str, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks):
    """Drop a request at any stage before publish. Its dates are free again and every team it reached is told."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    emails = service.cancel(session, caller, request)
    session.commit()
    notifications.send_after_commit(session, background_tasks, emails)
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    return detail(session, caller, request)


@router.delete("/{request_id}", status_code=status.HTTP_200_OK, response_model=DetailResponse)
def delete_event_request(request_id: str, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks):
    """Delete a cancelled request for good. Its history stays; Design's Notion card goes to the trash."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    page_id = service.delete(session, caller, request)
    session.commit()
    if page_id:
        background_tasks.add_task(notion.trash_card, page_id)
    pipeline_calendar.sync_after_commit(background_tasks, request_id)
    return DetailResponse(detail="Request deleted")


@router.put("/{request_id}/briefs/{team}", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def save_event_request_brief(
    request_id: str,
    team: PipelineTeam,
    body: SaveBriefRequest,
    session: DB,
    caller: CurrentCaller,
    background_tasks: BackgroundTasks,
):
    """Save the Design or Logistics brief as a draft; submit checks it."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    service.save_brief(session, caller, request, team, body.brief)
    session.commit()
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    return detail(session, caller, request)


@router.put("/{request_id}/deliverables/{team}", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def save_event_request_deliverable(
    request_id: str, team: PipelineTeam, body: SaveDeliverableRequest, session: DB, caller: CurrentCaller
):
    """Save Logistics' confirmation or Media's shares as a draft while the part is open; finishing checks it."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    service.save_deliverable(session, caller, request, team, body.deliverable)
    session.commit()
    return detail(session, caller, request)


@router.post(
    "/{request_id}/deliverables/logistics/meet", status_code=status.HTTP_200_OK, response_model=EventRequestDetail
)
def generate_event_request_meet(request_id: str, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks):
    """Logistics has a Google Meet link made on the club's calendar, from the confirmation's dates and times.

    The calendar call happens before the row is locked, so nothing waits on
    Google; generating again replaces the earlier link and drops its calendar event.
    """
    request = service.get_request_for(session, caller, request_id)
    schedule = service.check_meet_generation(session, caller, request)
    title, description = service.meet_title(request, service.get_task(request, PipelineTeam.LOGISTICS))
    cohost_emails = [request.presenter_email] if request.presenter_email else ()
    try:
        meeting = google_meet.create_meeting(title, description, schedule, cohost_emails=cohost_emails)
    except google_meet.MeetError as error:
        logger.error("Request %s: Google refused the Meet link (%s)", request_id, error)
        raise PipelineConflict("meet_failed", f"Google could not create the link: {error}", 502) from error
    try:
        request = service.get_request_for(session, caller, request_id, lock=True)
        replaced, push_kicked = service.set_meet_link(session, caller, request, meeting)
        is_published = request.stage == EventRequestStage.PUBLISHED
        session.commit()
    except Exception:
        session.rollback()
        # Nothing refers to the event any more; a stray one on the calendar would only confuse.
        service.drop_meeting(meeting.event_id)
        raise
    service.drop_meeting(replaced)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    if push_kicked:
        background_tasks.add_task(push_delivery.kick)
    if is_published:
        reset_leaderboard_cache_best_effort()
    return detail(session, caller, request)


POSTER_TYPES = {"image/png", "image/jpeg", "image/webp"}
MAX_POSTER_BYTES = 10 * 1024 * 1024


@router.post("/{request_id}/poster", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def upload_event_request_poster(
    request_id: str,
    file: Annotated[UploadFile, File()],
    session: DB,
    caller: CurrentCaller,
    client: R2Client,
    background_tasks: BackgroundTasks,
):
    """Design hands over the poster: stored in R2 like any event image, and the event's image once published."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    service.check_poster_upload(session, caller, request)
    if file.content_type not in POSTER_TYPES:
        raise PipelineConflict("not_an_image", "The poster must be a PNG, JPEG or WebP image", 422)
    content = file.file.read(MAX_POSTER_BYTES + 1)
    if len(content) > MAX_POSTER_BYTES:
        raise PipelineConflict("too_large", "The poster must be 10 MB or smaller", 422)
    key = f"event-images/{uuid.uuid4()}{get_extension(file.filename, file.content_type)}"
    client.put_object(Bucket=config.R2_BUCKET_NAME, Key=key, Body=content, ContentType=file.content_type)
    poster_emails = service.set_poster(session, caller, request, f"{config.R2_PUBLIC_URL.rstrip('/')}/{key}")
    is_published = request.stage == EventRequestStage.PUBLISHED
    session.commit()
    notifications.send_after_commit(session, background_tasks, poster_emails)
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    if is_published:
        reset_leaderboard_cache_best_effort()
    return detail(session, caller, request)


TEMPLATE_TYPES = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.oasis.opendocument.presentation": ".odp",
}
MAX_TEMPLATE_BYTES = 30 * 1024 * 1024


@router.post("/{request_id}/template", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def upload_event_request_template(
    request_id: str,
    session: DB,
    caller: CurrentCaller,
    client: R2Client,
    file: Annotated[UploadFile | None, File()] = None,
    url: Annotated[str | None, Form()] = None,
):
    """Design hands over the presentation template: a PDF or PowerPoint file, or a link (Google Slides)."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    service.check_template_upload(session, caller, request)
    if file is not None:
        extension = TEMPLATE_TYPES.get(file.content_type or "")
        if extension is None:
            raise PipelineConflict("not_a_presentation", "The template must be a PDF or a PowerPoint file", 422)
        content = file.file.read(MAX_TEMPLATE_BYTES + 1)
        if len(content) > MAX_TEMPLATE_BYTES:
            raise PipelineConflict("too_large", "The template must be 30 MB or smaller", 422)
        key = f"event-templates/{uuid.uuid4()}{extension}"
        client.put_object(Bucket=config.R2_BUCKET_NAME, Key=key, Body=content, ContentType=file.content_type)
        name = (file.filename or f"template{extension}")[:200]
        service.set_template(session, caller, request, f"{config.R2_PUBLIC_URL.rstrip('/')}/{key}", name)
    elif url and event_deliverables.is_web_link(url):
        service.set_template(session, caller, request, url.strip()[:500], None)
    else:
        raise PipelineConflict("no_template", "Send a file or a web link", 422)
    is_published = request.stage == EventRequestStage.PUBLISHED
    session.commit()
    if is_published:
        refresh_attendance_points_cache()
    return detail(session, caller, request)


@router.delete("/{request_id}/template", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def remove_event_request_template(request_id: str, session: DB, caller: CurrentCaller):
    """Design takes the template back. The stored file stays in R2, like a replaced poster."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    service.set_template(session, caller, request, None, None)
    is_published = request.stage == EventRequestStage.PUBLISHED
    session.commit()
    if is_published:
        refresh_attendance_points_cache()
    return detail(session, caller, request)


@router.put(
    "/{request_id}/tasks/{team}/extras/{item}", status_code=status.HTTP_200_OK, response_model=EventRequestDetail
)
def tick_event_request_extra(
    request_id: str, team: PipelineTeam, item: str, body: TickRequest, session: DB, caller: CurrentCaller
):
    """The team ticks or unticks one of its extras: hospitality, bus, organised, campaign, coverage."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    service.tick(session, caller, request, team, item, body.done)
    is_published = request.stage == EventRequestStage.PUBLISHED
    session.commit()
    if is_published:
        refresh_attendance_points_cache()
    return detail(session, caller, request)


@router.post("/{request_id}/submit", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def submit_event_request(request_id: str, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks):
    """Send a complete request to Design and Logistics. A 422 lists every missing field."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    emails = service.submit(session, caller, request)
    session.commit()
    notifications.send_after_commit(session, background_tasks, emails)
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    return detail(session, caller, request)


@router.post(
    "/{request_id}/return",
    status_code=status.HTTP_200_OK,
    response_model=EventRequestDetail,
    dependencies=[Depends(Require(Perm.PIPELINE_DESIGN))],
)
def return_event_request(
    request_id: str, body: ReturnRequest, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks
):
    """Design sends the request back with notes: once, within two days. The team has 12 hours."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    email = service.return_request(session, caller, request, body.notes)
    session.commit()
    notifications.send_after_commit(session, background_tasks, [email])
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    return detail(session, caller, request)


@router.post("/{request_id}/resubmit", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def resubmit_event_request(request_id: str, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks):
    """The team sends its fixed request back to Design. Late costs points, applied at publish."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    email = service.resubmit(session, caller, request)
    session.commit()
    notifications.send_after_commit(session, background_tasks, [email])
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    return detail(session, caller, request)


@router.post("/{request_id}/tasks/{team}/complete", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def complete_event_request_task(
    request_id: str, team: PipelineTeam, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks
):
    """A team finishes its part. Logistics finishes by confirming the event, which may move its dates."""
    if team == PipelineTeam.LOGISTICS:
        with service.booking_lock(session):
            request = service.get_request_for(session, caller, request_id, lock=True)
            logistics_before = service.get_task(request, team)
            old_meet_event_id = (
                (logistics_before.deliverable or {}).get("meet_event_id") if logistics_before is not None else None
            )
            emails = service.complete(session, caller, request, team)
            is_published = request.stage == EventRequestStage.PUBLISHED
            session.commit()
        # A generated Meet link's calendar event follows the confirmed times (or is dropped if switched on-site).
        task = service.get_task(request, team)
        new_meet_event_id = (task.deliverable or {}).get("meet_event_id") if task is not None else None
        if old_meet_event_id and old_meet_event_id != new_meet_event_id:
            background_tasks.add_task(service.drop_meeting, old_meet_event_id)
        if task is not None and task.deliverable and new_meet_event_id:
            title, description = service.meet_title(request, task)
            background_tasks.add_task(service.sync_meeting, request.id, dict(task.deliverable), title, description)
        if is_published:
            background_tasks.add_task(push_delivery.kick)
            reset_leaderboard_cache_best_effort()
    else:
        request = service.get_request_for(session, caller, request_id, lock=True)
        emails = service.complete(session, caller, request, team)
        session.commit()
    notifications.send_after_commit(session, background_tasks, emails)
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    return detail(session, caller, request)


@router.post("/{request_id}/publish", status_code=status.HTTP_200_OK, response_model=EventRequestDetail)
def publish_event_request(
    request_id: str,
    session: DB,
    caller: CurrentCaller,
    background_tasks: BackgroundTasks,
    body: PublishRequest | None = None,
):
    """Publish a ready request's draft event in /events, opening registration with it unless told not to."""
    request = service.get_request_for(session, caller, request_id, lock=True)
    service.publish(session, caller, request, body.open_registration if body else True)
    session.commit()
    notion.sync_after_commit(background_tasks, request)
    pipeline_calendar.sync_after_commit(background_tasks, request.id)
    # Best-effort, as after POST /events/: the leaderboard app caches events.
    try:
        reset_leaderboard_cache()
    except Exception as cache_error:
        logger.error(cache_error)
    return detail(session, caller, request)


@router.get("/{request_id}/qr", status_code=status.HTTP_200_OK, response_class=Response)
def get_event_request_qr(
    request_id: str, session: DB, caller: CurrentCaller, format: Annotated[Literal["png", "svg"], Query()] = "png"
):
    """Download a scannable QR code pointing to the request's public event page."""
    request = service.get_request_for(session, caller, request_id)
    if request.event_id is None:
        raise PipelineConflict(
            "no_event", "Submit the request first to generate an event link and QR code", status.HTTP_409_CONFLICT
        )
    if not event_qr.event_public_url(request.event_id):
        raise PipelineConflict(
            "member_app_url_not_set", "Public website URL is not configured", status.HTTP_503_SERVICE_UNAVAILABLE
        )
    payload, media_type = event_qr.render_event_qr(request.event_id, fmt=format)
    return Response(
        content=payload,
        media_type=media_type,
        headers={"Content-Disposition": f'inline; filename="event-{request.event_id}-qr.{format}"'},
    )

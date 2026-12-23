import logging
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status

from app.DB import (
    events as events_queries,
    forms as form_queries,
    recommendations as rec_queries,
    submissions as submission_queries,
    logs as log_queries,
)

from app.routers.models import (
    EventPointsResponse,
    UpdateEventPoints,
    EventHistoryItem,
    EventPerson_model,
    EventHistoryResponse,
    PaginatedEvents_model,
    Events_model,
    EventsWithContentLinks_model,
    ConflictResponse,
    NotFoundResponse,
    Form_model,
    Open_Events_model,
    ApplicantDepartment_model,
    Get_Submission_model,
    SubmissionRecommendation_model,
    createEvent_model,
    Member_model,
    MemberBonus_model,
    MemberEvents_model,
    LegacyParticipation_model,
    EventWithAttendance_model,
    EventDetailsModel,
    EventContentLink_model,
    InternalServerErrorResponse,
    UpdateEventModel,
    UpdateEventRegistration_model,
    UpdateEventStatus_model,
    UpdateEventMeetingUrl_model,
    CreateEventContentLink_model,
    UpdateEventContentLink_model,
    DriveRecordingCandidatesResponse,
    DriveFileMakePublicResponse_model,
)
from app.clients import GDrive
from app.helpers import CurrentMember, MemberOrGuest
from app.leaderboard_cache import reset_leaderboard_cache_best_effort, refresh_attendance_points_cache
from app.services.events import create_full_event
from app.services import event_points
from app.services.google_client import set_form_publish_state
from app.semesters import resolve_semester
from time import perf_counter
from typing import Annotated, Literal
from sqlalchemy.exc import IntegrityError
from sqlalchemy import select
from app.exceptions import DataIntegrityError, DriveIntegrationNotConfigured, PermissionDenied, RegistrationNotSupported
from app.dependencies import DB
from sqlalchemy.orm import Session
from app.DB import event_pipeline as pipeline_queries
from app.DB.schema import (
    Events,
    EventHistoryAction,
    EventRequests,
    EventRequestLocationScope,
    EventRequestStage,
    EventsContentLinkKind,
    EventsLocationType,
    EventsMeetingUrlVisibility,
    EventsStatus,
    FormRegistrationStatus,
    Forms,
    FormType,
    Members,
    PipelineHistoryAction,
)
from app.services import (
    event_history,
    event_lifecycle,
    event_pipeline,
    pipeline_amendment,
    pipeline_calendar,
    pipeline_history,
    pipeline_notifications,
    pipeline_notion,
)
from app.services.push import cases as push_cases
from app.services.push import delivery as push_delivery

from app.routers.responses import DetailResponse
from app.services.permissions.catalogue import Perm
from app.services.permissions.dependencies import CurrentAccess, CurrentCaller
from app.services.permissions.guards import Require, Staff, SuperAdmin
from app.services import event_deletion
from app.services import pipeline_event
from app.services.permissions.departments import event_departments


logger = logging.getLogger(__name__)


router = APIRouter(prefix="/events", tags=["events"])


def _semester_id(session: Session, semester: int | str) -> str:
    """The row id of the semester a ``?semester=<hijri code>`` filter names."""
    try:
        hijri_code = int(semester)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Semester '{semester}' not found")
    return resolve_semester(session, hijri_code).id


def _serialize_event_with_meeting_policy(
    event: Events, *, is_staff: bool = False, is_accepted: bool = False
) -> EventsWithContentLinks_model:
    model = EventsWithContentLinks_model.model_validate(event)
    allowed_url = event_lifecycle.visible_meeting_url(
        model.meeting_url, model.meeting_url_visibility, is_staff=is_staff, is_accepted=is_accepted
    )
    if not is_staff and event.status != EventsStatus.PUBLISHED:
        # A draft (an events-pipeline request's, from submit) is nobody's to join yet.
        allowed_url = None
    if allowed_url != model.meeting_url:
        return model.model_copy(update={"meeting_url": allowed_url})
    return model


@router.get("/", status_code=status.HTTP_200_OK, response_model=list[EventsWithContentLinks_model])
def get_all_events(session: DB, access: CurrentAccess, semester: Annotated[int | str, Query()] = "all"):
    logger.info("Fetching all events")
    start = perf_counter()
    logger.info("Querying events from database")
    if semester == "all":
        events = events_queries.get_events(session)
    else:
        events = events_queries.get_events_by_semester(session, _semester_id(session, semester))
    is_staff = access.can(Perm.EVENTS_VIEW)
    linked_by_event = (
        pipeline_queries.get_requests_for_events(session, [event.id for event in events if event.id is not None])
        if is_staff
        else {}
    )
    end = perf_counter()
    logger.info(
        f"fetched [{len(events)}] events DB took [{(end - start) * 1000:.2f}]ms to execute (semester={semester})"
    )
    out: list[EventsWithContentLinks_model] = []
    for event in events:
        model = _serialize_event_with_meeting_policy(event)
        linked = linked_by_event.get(event.id) if event.id is not None else None
        if linked is not None:
            updates: dict[str, str] = {"pipeline_request_id": linked.id}
            if pipeline_event.holds(linked):
                updates["in_pipeline_request_id"] = linked.id
            model = model.model_copy(update=updates)
        out.append(model)
    return out


@router.get(
    "/paginated",
    status_code=status.HTTP_200_OK,
    response_model=PaginatedEvents_model,
    dependencies=[Depends(Require(Perm.EVENTS_VIEW))],
)
def list_events_paginated(
    session: DB,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    semester: Annotated[int | str, Query()] = "all",
    status_filter: Annotated[Literal["draft", "published", "cancelled"] | None, Query(alias="status")] = None,
    phase: Annotated[Literal["upcoming", "live", "ended"] | None, Query()] = None,
    registration_status: Annotated[Literal["none", "not_open", "open", "closed"] | None, Query()] = None,
    search: Annotated[str | None, Query()] = None,
    exclude_custom: Annotated[bool, Query()] = False,
):
    """One page of events for the admin table - filtered and counted in the
    database. The full-array GET / is left intact for the leaderboard app and
    the dashboard aggregates."""
    semester_id = _semester_id(session, semester) if semester != "all" else None
    local_now = event_lifecycle.riyadh_now()

    offset = (page - 1) * page_size
    total = events_queries.count_events(
        session,
        semester_id=semester_id,
        status=status_filter,
        search=search,
        exclude_custom=exclude_custom,
        phase=phase,
        registration_status=registration_status,
        local_now=local_now,
    )
    items = events_queries.get_events_paginated(
        session,
        page_size,
        offset,
        semester_id=semester_id,
        status=status_filter,
        search=search,
        exclude_custom=exclude_custom,
        phase=phase,
        registration_status=registration_status,
        local_now=local_now,
    )
    total_pages = (total + page_size - 1) // page_size if page_size else 0
    return {"items": items, "total": total, "page": page, "page_size": page_size, "total_pages": total_pages}


@router.get("/{event_id:int}", status_code=status.HTTP_200_OK, response_model=EventsWithContentLinks_model)
def get_event_by_id(event_id: int, session: DB, member: MemberOrGuest, access: CurrentAccess):
    """The event row the leaderboard app and the admin pages read. Published
    content links ride along; drafts are filtered server-side. Non-public
    meeting URLs are stripped unless the caller is staff or an accepted registrant."""
    event = events_queries.get_event_by_id(session, event_id)
    events_queries.attach_published_content_links_of_event(session, event)
    events_queries.attach_form_and_lifecycle_of_event(session, event)
    session.flush()
    is_staff = access.can(Perm.EVENTS_VIEW)
    is_accepted = False
    if (
        not is_staff
        and member is not None
        and event.meeting_url
        and event.meeting_url_visibility == EventsMeetingUrlVisibility.ACCEPTED
    ):
        is_accepted = submission_queries.is_member_accepted_for_event(session, event.id, member.id)
    model = _serialize_event_with_meeting_policy(event, is_staff=is_staff, is_accepted=is_accepted)
    if is_staff:
        linked = pipeline_queries.get_request_for_event(session, event.id)
        if linked is not None:
            updates: dict[str, str] = {"pipeline_request_id": linked.id}
            if pipeline_event.holds(linked):
                updates["in_pipeline_request_id"] = linked.id
            return model.model_copy(update=updates)
    return model


@router.get("/{event_id:int}/form", status_code=status.HTTP_200_OK, response_model=Form_model)
def get_event_form(event_id: int, session: DB, access: CurrentAccess):
    """The event's registration form. The Google ids and the organizers' emails are blank unless the caller is staff."""
    form = form_queries.get_form_by_event_id(session, event_id)
    event_lifecycle.attach_form_lifecycle(form)
    model = Form_model.model_validate(form)
    if access.can(Perm.EVENTS_VIEW):
        return model
    return model.model_copy(
        update={"google_form_id": None, "google_watch_id": None, "admin_google_email": None, "granted_emails": []}
    )


@router.get("/open", status_code=status.HTTP_200_OK, response_model=list[Open_Events_model])
def get_registrable_events(session: DB):
    """returns events + their associated form"""
    start = perf_counter()
    logger.info("Querying open events from database")
    open_events = events_queries.get_open_events(session)
    end = perf_counter()
    logger.info(f"fetched [{len(open_events)}] open events DB took [{(end - start) * 1000:.2f}]ms to execute")
    return open_events


@router.get("/me", status_code=status.HTTP_200_OK, response_model=MemberEvents_model)
def get_my_events(member: CurrentMember, session: DB):
    attended_raw, participated_raw, bonuses_raw = events_queries.get_member_events(session, member.id)
    return MemberEvents_model(
        attended=[EventWithAttendance_model(**e) for e in attended_raw],
        participated=[LegacyParticipation_model(**e) for e in participated_raw],
        bonuses=[MemberBonus_model(**b) for b in bonuses_raw],
    )


@router.get(
    "/{event_id:int}/history",
    status_code=status.HTTP_200_OK,
    response_model=EventHistoryResponse,
    dependencies=[Depends(Require(Perm.EVENTS_VIEW))],
)
def get_event_history(event_id: int, session: DB):
    """Who did what to the event from /events, and when, oldest first. It outlives a deleted event."""
    request = pipeline_queries.get_request_for_event(session, event_id)
    return EventHistoryResponse(
        items=[
            EventHistoryItem(
                action=row.action,
                at=row.at,
                actor=EventPerson_model(member_id=row.actor.id, name=row.actor.name) if row.actor else None,
                details=row.details,
            )
            for row in event_history.for_event(session, event_id)
        ],
        pipeline_request_id=request.id if request else None,
    )


@router.get(
    "/{event_id:int}/details",
    status_code=status.HTTP_200_OK,
    response_model=EventDetailsModel,
    dependencies=[Depends(Require(Perm.EVENTS_VIEW))],
)
def get_event_details(event_id: int, session: DB):
    """return an event + its associated actions, this is needed by the frontend to populate the update event form with the current event data and associated actions"""
    event = events_queries.get_event_by_id(session, event_id)
    actions = events_queries.get_actions_by_event_id(session, event_id)
    if not event or not actions:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    # Admin view: every content link (published or not), as its own list -
    # never attached onto the event object, so only a code path that asks for
    # the whole set can ever return it (a serializer reading the event row
    # sees published rows only, or none).
    attendance_log = log_queries.get_attendable_logs(session, event_id)
    local_now = event_lifecycle.riyadh_now()
    event_lifecycle.attach_event_phase(event, local_now)
    form = session.scalar(select(Forms).where(Forms.event_id == event_id))
    if form is not None:
        event_lifecycle.attach_form_lifecycle(form, event, local_now)
    return {
        "event": event,
        "form": form,
        "attendance_points": log_queries.get_log_points(session, attendance_log.id) if attendance_log else None,
        "actions": actions,
        "responsible": _person(event.responsible_member),
        "created_by": _person(event.creator),
        "content_links": events_queries.get_event_content_links(session, event_id, published_only=False),
    }


@router.get(
    "/{event_id:int}/points", response_model=EventPointsResponse, dependencies=[Depends(Require(Perm.EVENTS_VIEW))]
)
def get_event_points(event_id: int, session: DB):
    event = events_queries.get_event_by_id(session, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return event_points.snapshot(session, event)


@router.put(
    "/{event_id:int}/points",
    response_model=EventPointsResponse,
    dependencies=[Depends(Require(Perm.EVENTS_EDIT, event_departments))],
)
def update_event_points(event_id: int, data: UpdateEventPoints, session: DB, member: CurrentMember):
    event = session.scalar(select(Events).where(Events.id == event_id).with_for_update())
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    before = event_points.snapshot(session, event)
    student, department = event_points.point_logs(session, event)
    log_queries.set_log_adjustment(session, student, data.student_adjustment)
    log_queries.set_log_adjustment(session, department, data.department_adjustment)
    after = event_points.snapshot(session, event)
    changed = event_history.changes(
        {"student_adjustment": before.student.adjustment, "department_adjustment": before.department.adjustment},
        {"student_adjustment": after.student.adjustment, "department_adjustment": after.department.adjustment},
    )
    if changed:
        event_history.record(session, event, EventHistoryAction.EDITED, member, changed)
    session.commit()
    refresh_attendance_points_cache()
    return after


def _person(member: Members | None) -> dict | None:
    return {"member_id": member.id, "name": member.name} if member else None


def _check_official_event(is_official: int | bool | None, location_type: EventsLocationType) -> None:
    if bool(is_official) and location_type == EventsLocationType.ONLINE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Official events must be on-site at the university (not online)",
        )


@router.post(
    "/",
    status_code=status.HTTP_201_CREATED,
    response_model=Events_model,
    responses={409: {"model": ConflictResponse, "description": "Event already exists"}},
    dependencies=[Depends(Require(Perm.EVENTS_CREATE))],
)
def create_event(event_data: createEvent_model, session: DB, member: CurrentMember, access: CurrentAccess):
    access.require(Perm.EVENTS_CREATE, event_data.department_id)
    _check_official_event(event_data.event.is_official, event_data.event.location_type)
    try:
        logger.info("Member [%s] creating New Event and Associated Form", member.id)
        new_event, _ = create_full_event(session, event_data, responsible_member_id=member.id, created_by=member.id)
        event_history.record(
            session,
            new_event,
            EventHistoryAction.CREATED,
            member,
            {
                "department_id": event_data.department_id,
                "department_action_id": event_data.department_action_id,
                "member_action_id": event_data.member_action_id,
            },
        )
        session.commit()
        session.refresh(new_event)
        event_lifecycle.attach_event_phase(new_event)

        # Best-effort: reset the leaderboard app's data cache so the new event is visible immediately.
        reset_leaderboard_cache_best_effort()
        logger.info("Leaderboard cache reset triggered after event creation")

        return new_event
    finally:
        logger.debug("request body: %s", event_data.model_dump(mode="json"))


@router.put(
    "/{event_id:int}",
    status_code=status.HTTP_200_OK,
    response_model=Events_model,
    responses={
        404: {"model": NotFoundResponse, "description": "Event not found"},
        409: {"model": ConflictResponse, "description": "Event already exists"},
        500: {"model": InternalServerErrorResponse, "description": "Internal server error"},
    },
    dependencies=[Depends(Require(Perm.EVENTS_EDIT, event_departments))],
)
def update_event(
    event_id: int, event_data: UpdateEventModel, session: DB, caller: CurrentCaller, background_tasks: BackgroundTasks
):
    member = caller.member
    # A pipeline draft is changed, published and dropped from its request, not from here.
    pipeline_event.refuse_if_held(session, event_id)
    try:
        logger.info(f"Updating Event [{event_id}]")
        # 1. Validate event dates early before locking
        _check_official_event(event_data.event.is_official, event_data.event.location_type)
        if event_data.event.end_datetime < event_data.event.start_datetime:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="End datetime must be after start datetime. For overnight events, the end date should be the next day.",
            )

        linked_request = pipeline_queries.get_request_for_event(session, event_id)
        if (
            bool(event_data.event.is_official)
            and linked_request is not None
            and linked_request.location_scope == EventRequestLocationScope.OUTSIDE
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Official events must be on-site at the university (off-campus events cannot be marked official)",
            )
        is_linked_published = linked_request is not None and linked_request.stage == EventRequestStage.PUBLISHED
        new_start_date = event_data.event.start_datetime.date()
        new_end_date = event_data.event.end_datetime.date()
        dates_moving = is_linked_published and (
            linked_request.start_date != new_start_date or linked_request.end_date != new_end_date
        )

        # Preserve Meet link on hybrid pipeline events when staying on the same dates (editing title/venue/etc.).
        # Moving dates via the plain /events form (which has no per-day mode picker) resets it to plain on-site.
        keep_meeting_url = bool(
            is_linked_published
            and not dates_moving
            and event_data.event.location_type == EventsLocationType.ON_SITE
            and "online" in (linked_request.day_modes or {}).values()
        )

        # Acquire booking lock and validate calendar availability when moving dates of a linked event.
        if dates_moving:
            with event_pipeline.booking_lock(session):
                # Only another request on those days refuses the move; the lockout and bans bind bookings, not edits.
                event_pipeline._check_bookable(
                    session, caller, new_start_date, new_end_date, linked_request.id, booking_rules=False
                )
                existing = session.scalar(select(Events).where(Events.id == event_id).with_for_update())
                before = event_history.snapshot(existing) if existing else {}
                push_before = push_cases.event_state(existing) if existing else {}
                points_before: dict = {}
                attendance_log = log_queries.get_attendable_logs(session, event_id)
                attendance_before = log_queries.get_log_points(session, attendance_log.id) if attendance_log else None
                if event_data.legacy_status is not None and existing is not None:
                    event_data.event.status = existing.status.value
                updated_event = events_queries.update_event(
                    session, event_id, event_data.event, keep_meeting_url=keep_meeting_url
                )
        else:
            # Serialize edits, including the first adjustment when no row exists yet.
            existing = session.scalar(select(Events).where(Events.id == event_id).with_for_update())
            before = event_history.snapshot(existing) if existing else {}
            push_before = push_cases.event_state(existing) if existing else {}
            points_before = {}
            attendance_log = log_queries.get_attendable_logs(session, event_id)
            attendance_before = log_queries.get_log_points(session, attendance_log.id) if attendance_log else None
            if event_data.legacy_status is not None and existing is not None:
                # An old app build sent the old status back: keep the event's own.
                event_data.event.status = existing.status.value
            updated_event = events_queries.update_event(
                session, event_id, event_data.event, keep_meeting_url=keep_meeting_url
            )
        assert updated_event != -1, f"Event with id [{event_id}] hit an IntegrityError while updating."

        if updated_event is None:
            logger.error(f"HTTP 404: Event [{event_id}] not found")
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
        logger.info(f"Updated Event [{event_id}]: {updated_event.name}")

        # 2. Get all logs for this event
        logs = log_queries.get_logs_by_event_id(session, event_id)
        if not logs or len(logs) < 2:
            logger.error(f"HTTP 500: Event [{event_id}] does not have expected logs")
            raise DataIntegrityError("Event logs not found")
        logger.info(f"Found [{len(logs)}] logs for event [{event_id}]")

        # 3. Identify department log and member log
        # Department log has DepartmentsLogs entries, member log doesn't
        department_log = None
        member_log = None
        for log_entry in logs:
            current_dept_id = log_queries.get_department_id_from_log(session, log_entry.id)
            if current_dept_id is not None:
                department_log = log_entry
            else:
                member_log = log_entry

        if not department_log or not member_log:
            logger.error(f"HTTP 500: Could not identify department and member logs for event [{event_id}]")
            raise DataIntegrityError("Could not identify logs")

        points_before = {
            "department_action_id": department_log.action_id,
            "member_action_id": member_log.action_id,
            "department_id": log_queries.get_department_id_from_log(session, department_log.id),
        }

        # 4. Actions list: first = department action, second = member action
        department_action = event_data.actions[0]
        member_action = event_data.actions[1]
        logger.info(f"Department action: [{department_action.action_id}], Member action: [{member_action.action_id}]")

        # 5. Update department log action_id
        log_queries.update_log_action_id(session, department_log.id, department_action.action_id)
        logger.info(f"Updated department log [{department_log.id}] action_id to [{department_action.action_id}]")

        # 6. Update member log action_id
        log_queries.update_log_action_id(session, member_log.id, member_action.action_id)
        logger.info(f"Updated member log [{member_log.id}] action_id to [{member_action.action_id}]")

        # 7. Handle department_id and/or days change
        current_dept_id = log_queries.get_department_id_from_log(session, department_log.id)
        new_dept_id = department_action.department_id
        current_dept_logs_count = log_queries.get_department_logs_count(session, department_log.id)

        new_days = (updated_event.end_datetime - updated_event.start_datetime).days + 1

        logger.info(
            f"Current: dept_id=[{current_dept_id}], days=[{current_dept_logs_count}]. New: dept_id=[{new_dept_id}], days=[{new_days}]"
        )

        # if Department changed - delete all and recreate
        if new_dept_id is not None and current_dept_id != new_dept_id:
            logger.info(f"Department changed from [{current_dept_id}] to [{new_dept_id}]")

            deleted_count = log_queries.delete_department_logs_by_log_id(session, department_log.id)
            logger.info(f"Deleted [{deleted_count}] old department logs for log [{department_log.id}]")

            for day in range(new_days):
                log_queries.create_department_log(session, new_dept_id, department_log.id)
            logger.info(f"Created [{new_days}] department logs for new department [{new_dept_id}]")

        # if Same department but days changed
        elif current_dept_logs_count != new_days:
            dept_id_to_use = new_dept_id if new_dept_id is not None else current_dept_id
            if dept_id_to_use is None:
                raise DataIntegrityError(
                    f"Log [{department_log.id}] has no department id and none was provided in the update"
                )

            # if days increased - add more department logs
            if new_days > current_dept_logs_count:
                days_to_add = new_days - current_dept_logs_count
                logger.info(
                    f"Days increased from [{current_dept_logs_count}] to [{new_days}], adding [{days_to_add}] department logs"
                )
                for _ in range(days_to_add):
                    log_queries.create_department_log(session, dept_id_to_use, department_log.id)
            # if Days decreased - remove some department logs
            else:
                days_to_remove = current_dept_logs_count - new_days
                logger.info(
                    f"Days decreased from [{current_dept_logs_count}] to [{new_days}], removing [{days_to_remove}] department logs"
                )
                log_queries.delete_n_department_logs(session, department_log.id, days_to_remove)

        if event_data.attendance_points is not None:
            attendance_log = log_queries.get_attendable_logs(session, event_id)
            if attendance_log is None:
                raise HTTPException(status_code=400, detail="Event has no attendable log")
            log_queries.set_log_points(session, attendance_log, event_data.attendance_points)

        changed = event_history.changes(before, event_history.snapshot(updated_event))
        if event_data.attendance_points is not None:
            changed |= event_history.changes(
                {"attendance_points": attendance_before}, {"attendance_points": event_data.attendance_points}
            )
        if points_before:
            points_after = {
                "department_action_id": event_data.actions[0].action_id,
                "member_action_id": event_data.actions[1].action_id,
                "department_id": event_data.actions[0].department_id or points_before["department_id"],
            }
            changed |= event_history.changes(points_before, points_after)
        recorded = (
            event_history.record(session, updated_event, EventHistoryAction.EDITED, member, changed)
            if changed
            else None
        )
        pushed = push_cases.event_changed(session, updated_event, push_before, recorded.id if recorded else None)
        synced = pipeline_amendment.sync_from_event_edit(
            session,
            member,
            updated_event,
            department_action_id=department_action.action_id,
            member_action_id=member_action.action_id,
        )
        calendar_request = pipeline_calendar.mark_event(session, event_id)
        session.commit()
        pipeline_calendar.sync_after_commit(background_tasks, calendar_request)
        if synced is not None:
            pipeline_notifications.send_after_commit(session, background_tasks, synced.emails)
            pipeline_notion.sync_after_commit(background_tasks, synced.request)
            if synced.meet_sync is not None:
                background_tasks.add_task(event_pipeline.sync_meeting, *synced.meet_sync)
            if synced.dropped_meet_event_id:
                background_tasks.add_task(event_pipeline.drop_meeting, synced.dropped_meet_event_id)
        if event_data.attendance_points is not None or "semester_id" in changed:
            refresh_attendance_points_cache()
        if pushed:
            background_tasks.add_task(push_delivery.kick)
        session.refresh(updated_event)
        event_lifecycle.attach_event_phase(updated_event)
        logger.info(f"Event [{event_id}] updated successfully")
        return updated_event

    finally:
        logger.debug("request body: %s", event_data.model_dump(mode="json"))


@router.get(
    "/{event_id:int}/deletion-impact",
    response_model=event_deletion.EventDeletionImpact,
    dependencies=[Depends(SuperAdmin)],
)
def get_event_deletion_impact(event_id: int, session: DB):
    event = events_queries.get_event_by_id(session, event_id)
    return event_deletion.impact(session, event)


@router.get(
    "/{event_id:int}/deletion-impact/{resource}",
    response_model=event_deletion.DeletionResourcePage,
    dependencies=[Depends(SuperAdmin)],
)
def get_event_deletion_resource(
    event_id: int,
    resource: str,
    session: DB,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    events_queries.get_event_by_id(session, event_id)
    return event_deletion.resource_page(session, event_id, resource, page, page_size)


@router.delete(
    "/{event_id:int}",
    status_code=status.HTTP_200_OK,
    responses={404: {"model": NotFoundResponse, "description": "Event not found"}},
    dependencies=[Depends(SuperAdmin)],
    response_model=DetailResponse,
)
def delete_event(event_id: int, session: DB, member: CurrentMember, background_tasks: BackgroundTasks):
    # A pipeline draft is changed, published and dropped from its request, not from here.
    pipeline_event.refuse_if_held(session, event_id)
    logger.info(f"Deleting Event [{event_id}]")

    event = events_queries.get_event_by_id(session, event_id)
    if not event:
        logger.error(f"HTTP 404: Event [{event_id}] not found")
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")

    # A pipeline request that published it goes too, through the foreign key:
    # its tasks, penalty and points, and its days are free again. Its history
    # stays, with this as the last entry, and its calendar entry comes off.
    calendar_request = pipeline_calendar.mark_event(session, event_id)
    request = pipeline_queries.get_request_for_event(session, event_id)
    if request is not None:
        pipeline_history.record(
            session,
            PipelineHistoryAction.EVENT_DELETED,
            member,
            request,
            {"event_id": event_id, "event_name": event.name},
        )
    event_history.record(session, event, EventHistoryAction.DELETED, member)
    event_name = event.name
    # Its cancellations still waiting would go with it (the foreign key): kept, and sent after the commit.
    kept = push_cases.event_deleted(session, event_id)
    events_queries.delete_event(session, event_id)
    session.commit()
    reset_leaderboard_cache_best_effort()
    pipeline_calendar.sync_after_commit(background_tasks, calendar_request)
    if kept:
        background_tasks.add_task(push_delivery.kick)
    logger.info(f"Event [{event_id}]: {event_name} deleted successfully")
    return {"detail": "Event deleted successfully"}


@router.put(
    "/{event_id:int}/status",
    status_code=status.HTTP_200_OK,
    response_model=Events_model,
    responses={404: {"model": NotFoundResponse, "description": "Event not found"}},
    dependencies=[Depends(Require(Perm.EVENTS_EDIT, event_departments))],
)
def update_event_status(
    event_id: int,
    status_data: UpdateEventStatus_model,
    session: DB,
    caller: CurrentCaller,
    background_tasks: BackgroundTasks,
):
    member = caller.member
    # A pipeline draft is changed, published and dropped from its request, not from here.
    pipeline_event.refuse_if_held(session, event_id)
    event = events_queries.get_event_by_id(session, event_id)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    old_status = event.status
    new_status = EventsStatus(status_data.status)
    if status_data.legacy_status == "closed" and event_lifecycle.riyadh_now() < event.start_datetime:
        # Old app builds: closing an event before its start was its cancellation.
        new_status = EventsStatus.CANCELLED
    linked_request = pipeline_queries.get_request_for_event(session, event_id)
    restoring_request = (
        linked_request is not None
        and linked_request.stage == EventRequestStage.CANCELLED
        and old_status == EventsStatus.CANCELLED
        and new_status == EventsStatus.PUBLISHED
    )
    push_before = push_cases.event_state(event)
    form = session.scalar(select(Forms).where(Forms.event_id == event_id))
    old_reg_status = form.registration_status if form is not None else None
    was_google_published = event_lifecycle.should_google_form_be_published(event, form)

    def _apply_status_change() -> tuple[EventRequests | None, tuple[EventRequests, str | None] | None]:
        event.status = new_status
        if new_status != old_status:
            now = event_lifecycle.utc_now()
            if new_status == EventsStatus.PUBLISHED:
                if event.published_at is None:
                    event.published_at = now
                event.cancelled_at = None
            elif new_status == EventsStatus.CANCELLED:
                event.cancelled_at = now
            elif new_status == EventsStatus.DRAFT:
                event.cancelled_at = None

        if form is not None and form.form_type != FormType.NONE:
            if new_status == EventsStatus.CANCELLED:
                form.registration_status = FormRegistrationStatus.CLOSED
            elif new_status == EventsStatus.DRAFT:
                form.registration_status = FormRegistrationStatus.NOT_OPEN
            elif new_status == EventsStatus.PUBLISHED:
                if status_data.legacy_status in ("active", "closed"):
                    form.registration_status = FormRegistrationStatus.CLOSED
                elif status_data.open_registration is True:
                    form.registration_status = FormRegistrationStatus.OPEN
                elif status_data.open_registration is False and form.registration_status == FormRegistrationStatus.OPEN:
                    form.registration_status = FormRegistrationStatus.NOT_OPEN

        recorded = None
        if event.status != old_status:
            recorded = event_history.record(
                session,
                event,
                EventHistoryAction.STATUS_CHANGED,
                member,
                {"status": [old_status.value, event.status.value]},
            )
        elif form is not None and old_reg_status is not None and form.registration_status != old_reg_status:
            event_history.record(
                session,
                event,
                EventHistoryAction.REGISTRATION_CHANGED,
                member,
                {"registration_status": [old_reg_status.value, form.registration_status.value]},
            )
        nonlocal pushed
        pushed = push_cases.event_changed(session, event, push_before, recorded.id if recorded else None)
        cancelled_req = (
            pipeline_amendment.sync_from_event_cancelled(session, member, event)
            if event.status == EventsStatus.CANCELLED and old_status != EventsStatus.CANCELLED
            else None
        )
        restored_req = (
            pipeline_amendment.sync_from_event_restored(session, member, event) if restoring_request else None
        )
        return cancelled_req, restored_req

    pushed = 0
    if restoring_request and linked_request is not None:
        with event_pipeline.booking_lock(session):
            # Refuse restoring onto days another request booked while this event was cancelled.
            event_pipeline._check_bookable(
                session,
                caller,
                event.start_datetime.date(),
                event.end_datetime.date(),
                linked_request.id,
                booking_rules=False,
            )
            cancelled_request, restored = _apply_status_change()
            session.commit()
    else:
        cancelled_request, restored = _apply_status_change()
        session.commit()

    # Sync attached Google Form publish state when effective Google Form publishing flips.
    # Best-effort: the event and form state in MySQL is the source of truth.
    is_google_published = event_lifecycle.should_google_form_be_published(event, form)
    if form is not None and form.google_form_id and is_google_published != was_google_published:
        try:
            set_form_publish_state(form.google_form_id, is_published=is_google_published)
        except Exception:
            logger.exception(
                "Failed to %s Google Form %s for event %s",
                "publish" if is_google_published else "unpublish",
                form.google_form_id,
                event_id,
            )

    if cancelled_request is not None:
        pipeline_notion.sync_after_commit(background_tasks, cancelled_request)
        pipeline_calendar.sync_after_commit(background_tasks, cancelled_request.id)
    if restored is not None:
        restored_request, dropped_meet_event_id = restored
        pipeline_notion.sync_after_commit(background_tasks, restored_request)
        pipeline_calendar.sync_after_commit(background_tasks, restored_request.id)
        if dropped_meet_event_id:
            background_tasks.add_task(event_pipeline.drop_meeting, dropped_meet_event_id)
    if pushed:
        background_tasks.add_task(push_delivery.kick)
    session.refresh(event)
    event_lifecycle.attach_event_phase(event)

    if event.status != old_status or (form is not None and form.registration_status != old_reg_status):
        reset_leaderboard_cache_best_effort()

    return event


@router.put(
    "/{event_id:int}/registration",
    status_code=status.HTTP_200_OK,
    response_model=Form_model,
    responses={
        404: {"model": NotFoundResponse, "description": "Event or form not found"},
        409: {"model": ConflictResponse, "description": "Event does not support registration"},
    },
    dependencies=[Depends(Require(Perm.EVENTS_EDIT, event_departments))],
)
def update_event_registration(
    event_id: int, reg_data: UpdateEventRegistration_model, session: DB, member: CurrentMember
):
    """Manage an event's registration status (not_open | open | closed)."""
    # A pipeline draft is changed, published and dropped from its request, not from here.
    pipeline_event.refuse_if_held(session, event_id)
    event = events_queries.get_event_by_id(session, event_id)
    form = form_queries.get_form_by_event_id(session, event_id)
    if form.form_type == FormType.NONE:
        raise RegistrationNotSupported(event_id)

    was_google_published = event_lifecycle.should_google_form_be_published(event, form)
    before = {"registration_status": form.registration_status.value}

    form.registration_status = FormRegistrationStatus(reg_data.registration_status)

    is_google_published = event_lifecycle.should_google_form_be_published(event, form)
    if form.google_form_id and is_google_published != was_google_published:
        try:
            set_form_publish_state(form.google_form_id, is_published=is_google_published)
        except Exception:
            logger.exception(
                "Failed to %s Google Form %s for event %s",
                "publish" if is_google_published else "unpublish",
                form.google_form_id,
                event_id,
            )

    after = {"registration_status": form.registration_status.value}
    changed = event_history.changes(before, after)
    if changed:
        event_history.record(session, event, EventHistoryAction.REGISTRATION_CHANGED, member, changed)

    session.commit()
    session.refresh(form)
    event_lifecycle.attach_form_lifecycle(form, event)
    reset_leaderboard_cache_best_effort()
    return form


@router.put(
    "/{event_id:int}/meeting-url",
    status_code=status.HTTP_200_OK,
    response_model=Events_model,
    responses={404: {"model": NotFoundResponse, "description": "Event not found"}},
    dependencies=[Depends(Require(Perm.EVENTS_EDIT, event_departments))],
)
def update_event_meeting_url(
    event_id: int,
    meeting_url_data: UpdateEventMeetingUrl_model,
    session: DB,
    member: CurrentMember,
    background_tasks: BackgroundTasks,
):
    """Set or clear the join link (and its visibility policy) on a remote event."""
    # A pipeline draft is changed, published and dropped from its request, not from here.
    pipeline_event.refuse_if_held(session, event_id)
    existing_event = events_queries.get_event_by_id(session, event_id)
    if existing_event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
    next_url = (
        meeting_url_data.meeting_url
        if "meeting_url" in meeting_url_data.model_fields_set
        else existing_event.meeting_url
    )
    if next_url and existing_event.location_type != EventsLocationType.ONLINE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="meeting_url can only be set on an online event"
        )
    if meeting_url_data.meeting_url_visibility == "accepted":
        form = session.scalar(select(Forms).where(Forms.event_id == event_id))
        if form is None or form.form_type == FormType.NONE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="meeting_url_visibility='accepted' requires registration",
            )
    old_url = existing_event.meeting_url
    old_visibility = existing_event.meeting_url_visibility.value
    push_before = push_cases.event_state(existing_event)
    events_queries.update_event_meeting_url(session, event_id, next_url, meeting_url_data.meeting_url_visibility)
    event = existing_event
    new_visibility = event.meeting_url_visibility.value
    recorded = None
    history_diff: dict[str, list[str | None]] = {}
    if old_url != event.meeting_url:
        history_diff["meeting_url"] = [old_url, event.meeting_url]
    if old_visibility != new_visibility:
        history_diff["meeting_url_visibility"] = [old_visibility, new_visibility]
    if history_diff:
        recorded = event_history.record(session, event, EventHistoryAction.MEETING_URL_CHANGED, member, history_diff)
    pushed = push_cases.event_changed(session, event, push_before, recorded.id if recorded else None)
    synced = pipeline_amendment.sync_from_event_edit(session, member, event)
    calendar_request = pipeline_calendar.mark_event(session, event_id)
    session.commit()
    pipeline_calendar.sync_after_commit(background_tasks, calendar_request)
    if synced is not None:
        pipeline_notifications.send_after_commit(session, background_tasks, synced.emails)
        pipeline_notion.sync_after_commit(background_tasks, synced.request)
        if synced.meet_sync is not None:
            background_tasks.add_task(event_pipeline.sync_meeting, *synced.meet_sync)
        if synced.dropped_meet_event_id:
            background_tasks.add_task(event_pipeline.drop_meeting, synced.dropped_meet_event_id)
    if pushed:
        background_tasks.add_task(push_delivery.kick)
    session.refresh(event)
    event_lifecycle.attach_event_phase(event)
    logger.info(f"Event [{event_id}] meeting url {'set' if next_url else 'cleared'} (visibility={new_visibility})")

    # Best-effort: the leaderboard app caches event data, so the link would otherwise
    # not appear until the next revalidation.
    reset_leaderboard_cache_best_effort()

    return event


_content_link_snapshot = events_queries.content_link_snapshot
_duplicate_label_error = events_queries.is_duplicate_label_error


MEDIA_CONTENT_KINDS = frozenset({EventsContentLinkKind.REPORT, EventsContentLinkKind.PHOTO})


def _label_taken_response(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def _require_content_link_access(session: Session, caller: CurrentCaller, event_id: int) -> bool:
    """Verify caller holds ``events.edit`` for the event or ``events.media_upload``.

    Returns True when the caller has full ``events.edit`` for this event, or
    False when they only hold ``events.media_upload`` (report/photo kinds only).
    """
    if not caller.access.can(Perm.EVENTS_EDIT) and not caller.access.can(Perm.EVENTS_MEDIA_UPLOAD):
        raise PermissionDenied(Perm.EVENTS_EDIT.value)
    events_queries.get_event_by_id(session, event_id)
    dept_ids = frozenset(events_queries.get_event_department_ids(session, event_id))
    if caller.access.can_any(Perm.EVENTS_EDIT, dept_ids):
        return True
    if caller.access.can(Perm.EVENTS_MEDIA_UPLOAD):
        return False
    raise PermissionDenied(Perm.EVENTS_EDIT.value)


@router.post(
    "/{event_id:int}/content-links",
    status_code=status.HTTP_201_CREATED,
    response_model=EventContentLink_model,
    responses={
        404: {"model": NotFoundResponse, "description": "Event not found"},
        409: {"model": ConflictResponse, "description": "A link with this label already exists"},
    },
    dependencies=[Depends(Staff)],
)
def create_event_content_link(
    event_id: int,
    link_data: CreateEventContentLink_model,
    session: DB,
    caller: CurrentCaller,
    background_tasks: BackgroundTasks,
):
    """Manually paste a link to event content (Drive/YouTube/report/photo) with the display
    label shown to members; published immediately unless ``published=false``."""
    can_edit = _require_content_link_access(session, caller, event_id)
    if not can_edit and link_data.kind not in MEDIA_CONTENT_KINDS:
        raise PermissionDenied(Perm.EVENTS_EDIT.value)
    member = caller.member
    if events_queries.is_content_link_label_taken(session, event_id, link_data.label):
        raise _label_taken_response("A content link with this label already exists for this event")
    # The unique index backstops the check above: two racing creates cannot
    # both pass the pre-check, and the loser is a 409 too. Any other
    # IntegrityError is not a label clash and stays an error.
    try:
        link = events_queries.create_event_content_link(session, event_id, link_data, created_by=member.id)
        event_history.record(
            session,
            event_id,
            EventHistoryAction.CONTENT_LINK_CHANGED,
            member,
            {"content_link": [None, _content_link_snapshot(link)]},
        )
        pushed = push_cases.content_added(session, link)
        session.commit()
        session.refresh(link)
        # The response carries the derived download_url too, same as the read
        # payloads - derive it once the row is settled.
        events_queries.set_download_url(link)
    except IntegrityError as exc:
        session.rollback()
        if not _duplicate_label_error(exc):
            raise
        raise _label_taken_response("A content link with this label already exists for this event")
    if pushed:
        background_tasks.add_task(push_delivery.kick)
    logger.info(f"Event [{event_id}] content link [{link.id}] created, kind [{link.kind}]")
    reset_leaderboard_cache_best_effort()
    return link


@router.put(
    "/{event_id:int}/content-links/{link_id}",
    status_code=status.HTTP_200_OK,
    response_model=EventContentLink_model,
    responses={
        404: {"model": NotFoundResponse, "description": "Link not found"},
        409: {"model": ConflictResponse, "description": "A link with this label already exists"},
    },
    dependencies=[Depends(Staff)],
)
def update_event_content_link(
    event_id: int,
    link_id: UUID,
    link_data: UpdateEventContentLink_model,
    session: DB,
    caller: CurrentCaller,
    background_tasks: BackgroundTasks,
):
    """Edit a content link's label/url/kind/published state. Links stay
    editable and deletable forever - nothing here clears or locks them."""
    can_edit = _require_content_link_access(session, caller, event_id)
    existing = events_queries.get_content_link(session, event_id, str(link_id))
    if not existing:
        logger.error(f"HTTP 404: Content link [{link_id}] not found for event [{event_id}]")
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content link not found")
    if not can_edit and (
        existing.kind not in MEDIA_CONTENT_KINDS
        or (link_data.kind is not None and link_data.kind not in MEDIA_CONTENT_KINDS)
    ):
        raise PermissionDenied(Perm.EVENTS_EDIT.value)
    member = caller.member
    before = _content_link_snapshot(existing)
    if link_data.label is not None and events_queries.is_content_link_label_taken(
        session, event_id, link_data.label, exclude_id=str(link_id)
    ):
        raise _label_taken_response("A content link with this label already exists for this event")
    try:
        link = events_queries.update_event_content_link(session, existing, link_data)
        # The response carries the derived download_url too, same as the read
        # payloads - derive it once the row is edited.
        events_queries.set_download_url(link)
        event_history.record(
            session,
            event_id,
            EventHistoryAction.CONTENT_LINK_CHANGED,
            member,
            {"content_link": [before, _content_link_snapshot(link)]},
        )
        # Published only now: to members it is new.
        pushed = push_cases.content_added(session, link) if not before["published"] else 0
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if not _duplicate_label_error(exc):
            raise
        raise _label_taken_response("A content link with this label already exists for this event")
    if pushed:
        background_tasks.add_task(push_delivery.kick)
    logger.info(f"Event [{event_id}] content link [{link_id}] updated")
    reset_leaderboard_cache_best_effort()
    return link


@router.delete(
    "/{event_id:int}/content-links/{link_id}",
    status_code=status.HTTP_200_OK,
    response_model=DetailResponse,
    responses={404: {"model": NotFoundResponse, "description": "Link not found"}},
    dependencies=[Depends(Staff)],
)
def delete_event_content_link(event_id: int, link_id: UUID, session: DB, caller: CurrentCaller):
    """Hard delete; a deleted link is gone from the event detail response."""
    can_edit = _require_content_link_access(session, caller, event_id)
    link = events_queries.get_content_link(session, event_id, str(link_id))
    if not link:
        logger.error(f"HTTP 404: Content link [{link_id}] not found for event [{event_id}]")
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Content link not found")
    if not can_edit and link.kind not in MEDIA_CONTENT_KINDS:
        raise PermissionDenied(Perm.EVENTS_EDIT.value)
    session.delete(link)
    session.flush()
    event_history.record(
        session,
        event_id,
        EventHistoryAction.CONTENT_LINK_CHANGED,
        caller.member,
        {"content_link": [_content_link_snapshot(link), None]},
    )
    session.commit()
    logger.info(f"Event [{event_id}] content link [{link_id}] deleted")
    reset_leaderboard_cache_best_effort()
    return {"detail": "Content link deleted successfully"}


@router.get(
    "/{event_id:int}/drive-recording-candidates",
    status_code=status.HTTP_200_OK,
    response_model=DriveRecordingCandidatesResponse,
    dependencies=[Depends(Require(Perm.EVENTS_EDIT, event_departments))],
)
def get_drive_recording_candidates(event_id: int, session: DB, member: CurrentMember, gdrive: GDrive):
    """Retrieve Google Meet recording candidates for an event using Meet API v2
    with fallback to legacy Drive folder search."""
    if not gdrive.is_configured():
        raise DriveIntegrationNotConfigured()

    event = events_queries.get_event_by_id(session, event_id)
    linked_ids = events_queries.get_all_linked_drive_file_ids(session)

    state, candidates = gdrive.find_recording_candidates(
        meeting_url=event.meeting_url,
        start_dt=event.start_datetime,
        end_dt=event.end_datetime,
        exclude_file_ids=linked_ids,
    )
    return {"state": state, "candidates": candidates}


@router.post(
    "/{event_id:int}/drive-recording-candidates/{file_id}/make-public",
    status_code=status.HTTP_200_OK,
    response_model=DriveFileMakePublicResponse_model,
    responses={
        404: {"model": NotFoundResponse, "description": "Event or recording candidate not found for this event"}
    },
    dependencies=[Depends(Require(Perm.EVENTS_EDIT, event_departments))],
)
def make_drive_recording_candidate_public(
    event_id: int, file_id: str, session: DB, member: CurrentMember, gdrive: GDrive
):
    """Grant public read permission ('anyone with the link can view') to a recording candidate."""
    if not gdrive.is_configured():
        raise DriveIntegrationNotConfigured()

    event = events_queries.get_event_by_id(session, event_id)
    linked_ids = events_queries.get_all_linked_drive_file_ids(session)
    state, candidates = gdrive.find_recording_candidates(
        meeting_url=event.meeting_url,
        start_dt=event.start_datetime,
        end_dt=event.end_datetime,
        exclude_file_ids=linked_ids,
    )
    is_candidate = file_id in {c["file_id"] for c in candidates}
    existing_links = events_queries.get_event_content_links(session, event.id, published_only=False)
    is_event_link = any(
        link.drive_file_id == file_id or (link.url and events_queries._drive_file_id_from_url(link.url) == file_id)
        for link in existing_links
    )
    if not (is_candidate or is_event_link):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Recording candidate not found for this event"
        )

    gdrive.make_public(file_id, raise_on_blocked=True)
    is_public = gdrive.is_file_public(file_id)
    return {"file_id": file_id, "is_public": is_public}


# TODO: move to submissions router.
@router.get(
    "/submissions/{event_id:int}",
    status_code=status.HTTP_200_OK,
    response_model=list[Get_Submission_model],
    dependencies=[Depends(Require(Perm.SUBMISSIONS_REVIEW, event_departments))],
)
def get_submissions_by_event(event_id: int, session: DB):
    try:
        submissions_data = submission_queries.get_submissions_by_event_id(session, event_id)
        if not submissions_data:
            return []

        event_semester_id = session.scalar(select(Events.semester_id).where(Events.id == event_id))
        member_ids = {row.id for row in submissions_data}
        admin_ids, admin_depts_by_member = rec_queries.get_applicant_admin_badges(
            session, event_semester_id, member_ids
        )
        recs_by_member = rec_queries.get_event_recommendations_by_member(session, event_id)

        # Transform to Submission_model objects
        submissions = []
        for row in submissions_data:
            member = Member_model(
                id=row.id,
                name=row.name,
                email=row.email,
                phone_number=row.phone_number,
                uni_id=row.uni_id,
                gender=row.gender,
                uni_level=row.uni_level,
                uni_college=row.uni_college,
            )

            submission = Get_Submission_model(
                member=member,
                submission_id=row.submission_id,
                submitted_at=row.submitted_at,
                form_type=row.form_type,
                submission_type=row.submission_type,
                is_accepted=bool(row.is_accepted),
                is_invited=bool(row.is_invited),
                google_submission_value=row.google_submission_value,
                event_id=row.event_id,
                form_id=row.form_id,
                google_form_id=row.google_form_id,
                is_admin=row.id in admin_ids,
                admin_departments=[
                    ApplicantDepartment_model.model_validate(d) for d in admin_depts_by_member.get(row.id, [])
                ],
                recommendations=[
                    SubmissionRecommendation_model.model_validate(r) for r in recs_by_member.get(row.id, [])
                ],
            )
            submissions.append(submission)

        return submissions
    except Exception:
        raise

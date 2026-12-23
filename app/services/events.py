"""Event write rules shared between the Events page and the events pipeline.

``create_full_event`` is shared by ``POST /events/`` and pipeline publish (the
caller commits). ``update_full_event`` and ``update_event_status`` hold the
rules for ``PUT /events/{id}`` and ``PUT /events/{id}/status``: each commits
inside ``booking_lock`` when booking days change and returns post-commit
``FollowUps`` for the route to pass to ``finish(..., commit=False)``.
"""

from contextlib import nullcontext
import logging

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.DB import event_pipeline as pipeline_queries
from app.DB import events as events_queries
from app.DB import forms as form_queries
from app.DB import logs as log_queries
from app.DB.schema import (
    EventHistoryAction,
    EventRequestLocationScope,
    EventRequestStage,
    Events,
    EventsLocationType,
    EventsStatus,
    FormRegistrationStatus,
    Forms,
    FormType,
    Logs,
)
from app.exceptions import DataIntegrityError
from app.routers.models import Form_model, UpdateEventModel, UpdateEventStatus_model, createEvent_model
from app.services import event_history, event_lifecycle
from app.services.event_follow_ups import FollowUps
from app.services.permissions.dependencies import Caller
from app.services.push import cases as push_cases

logger = logging.getLogger(__name__)


def check_official_event(is_official: int | bool | None, location_type: EventsLocationType) -> None:
    if bool(is_official) and location_type == EventsLocationType.ONLINE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Official events must be on-site at the university (not online)",
        )


def create_full_event(
    session: Session, event_data: createEvent_model, *, responsible_member_id: int, created_by: int
) -> tuple[Events, Logs]:
    """Returns the event and its department log (where department points and discounts go).

    ``responsible_member_id`` is who answers for the event, ``created_by`` who is
    creating it now; the same member on ``POST /events/``, often not in the pipeline.
    """
    # 1. create event (smart default: accepted-only meeting link when registration is required)
    form_type = FormType(event_data.form_type)
    event_payload = event_data.event
    if "meeting_url_visibility" not in event_payload.model_fields_set:
        event_payload = event_payload.model_copy(
            update={"meeting_url_visibility": "public" if form_type == FormType.NONE else "accepted"}
        )
    new_event = events_queries.create_event(session, event_payload, responsible_member_id, created_by)
    logger.info(
        "Created Event [%s]: %s, responsible member [%s], created by member [%s]",
        new_event.id,
        new_event.name,
        responsible_member_id,
        created_by,
    )

    # 2. create associated form
    if form_type == FormType.NONE:
        initial_reg_status = FormRegistrationStatus.NOT_OPEN
    else:
        if event_data.registration_status is not None:
            initial_reg_status = FormRegistrationStatus(event_data.registration_status)
        elif new_event.status == EventsStatus.PUBLISHED:
            initial_reg_status = FormRegistrationStatus.OPEN
        else:
            initial_reg_status = FormRegistrationStatus.NOT_OPEN

    new_form = form_queries.create_form(
        session, Form_model(event_id=new_event.id, form_type=form_type, registration_status=initial_reg_status.value)
    )
    logger.info(f"Created Form [{new_form.id}] for Event [{new_event.id}]")

    # 3. create logs for event
    department_log = log_queries.create_log(session, new_event.id, event_data.department_action_id)
    # the member-type Logs row is looked up later by (event_id, action_id) via
    # get_attendable_logs, not through this reference, so it is create-only here.
    log_queries.create_log(session, new_event.id, event_data.member_action_id)

    # 4. give department points for each day
    days = (event_data.event.end_datetime - event_data.event.start_datetime).days + 1
    for day in range(days):
        logger.info(f"Giving department {event_data.department_id} points for day [{day + 1}]/[{days}]")
        log_queries.create_department_log(session, event_data.department_id, department_log.id)

    logger.info(
        f"Created logs for event department: [{event_data.department_action_id}] and member: [{event_data.member_action_id}]"
    )
    return new_event, department_log


def update_full_event(
    session: Session, event_id: int, event_data: UpdateEventModel, caller: Caller
) -> tuple[Events, FollowUps]:
    """Update an event, its action logs, points, history, and any linked pipeline request.

    Holds ``booking_lock`` through ``session.commit()`` when moving dates of a
    published pipeline event. Returns ``(updated_event, follow_ups)`` for
    ``finish(..., commit=False)``.
    """
    # Local import avoids an import cycle because pipeline_event imports create_full_event from here.
    from app.services import event_pipeline, pipeline_amendment, pipeline_event

    member = caller.member
    # A pipeline draft is changed, published and dropped from its request, not from here.
    pipeline_event.refuse_if_held(session, event_id)
    logger.info(f"Updating Event [{event_id}]")

    # 1. Validate event dates and official eligibility early before locking
    check_official_event(event_data.event.is_official, event_data.event.location_type)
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
    dates_moving = bool(
        linked_request is not None
        and is_linked_published
        and (linked_request.start_date != new_start_date or linked_request.end_date != new_end_date)
    )

    # Preserve Meet link on hybrid pipeline events when staying on the same dates (editing title/venue/etc.).
    # Moving dates via the plain /events form (which has no per-day mode picker) resets it to plain on-site.
    keep_meeting_url = bool(
        linked_request is not None
        and is_linked_published
        and not dates_moving
        and event_data.event.location_type == EventsLocationType.ON_SITE
        and "online" in (linked_request.day_modes or {}).values()
    )

    # Acquire booking lock and hold it through commit when moving dates of a linked event.
    lock_ctx = event_pipeline.booking_lock(session) if dates_moving else nullcontext()
    with lock_ctx:
        if dates_moving and linked_request is not None:
            # Only another request on those days refuses the move; the lockout and bans bind bookings, not edits.
            event_pipeline.check_bookable(
                session, caller, new_start_date, new_end_date, linked_request.id, booking_rules=False
            )

        # Serialize edits, including the first adjustment when no row exists yet.
        existing = session.scalar(select(Events).where(Events.id == event_id).with_for_update())
        before = event_history.snapshot(existing) if existing else {}
        push_before = push_cases.event_state(existing) if existing else {}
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

            for _ in range(new_days):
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
        follow_ups = pipeline_amendment.sync_from_event_edit(
            session,
            member,
            updated_event,
            department_action_id=department_action.action_id,
            member_action_id=member_action.action_id,
        ).merge(
            FollowUps(
                push=bool(pushed),
                refresh_points_cache=event_data.attendance_points is not None or "semester_id" in changed,
            )
        )
        session.commit()

    return updated_event, follow_ups


def update_event_status(
    session: Session, event_id: int, status_data: UpdateEventStatus_model, caller: Caller
) -> tuple[Events, FollowUps, tuple[str, bool] | None]:
    """Update an event's status, form registration status, history, and linked pipeline stage.

    Holds ``booking_lock`` through ``session.commit()`` when restoring a
    cancelled pipeline event. Returns ``(event, follow_ups, google_form_sync)``,
    where ``google_form_sync`` is ``(google_form_id, is_published)`` if the
    attached Google Form's publish state flipped.
    """
    from app.services import event_pipeline, pipeline_amendment, pipeline_event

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

    lock_ctx = (
        event_pipeline.booking_lock(session) if restoring_request and linked_request is not None else nullcontext()
    )
    with lock_ctx:
        if restoring_request and linked_request is not None:
            # Refuse restoring onto days another request booked while this event was cancelled.
            event_pipeline.check_bookable(
                session,
                caller,
                event.start_datetime.date(),
                event.end_datetime.date(),
                linked_request.id,
                booking_rules=False,
            )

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
        pushed = push_cases.event_changed(session, event, push_before, recorded.id if recorded else None)
        cancelled_fu = (
            pipeline_amendment.sync_from_event_cancelled(session, member, event)
            if event.status == EventsStatus.CANCELLED and old_status != EventsStatus.CANCELLED
            else FollowUps()
        )
        restored_fu = (
            pipeline_amendment.sync_from_event_restored(session, member, event) if restoring_request else FollowUps()
        )
        cache_needed = event.status != old_status or (form is not None and form.registration_status != old_reg_status)
        follow_ups = cancelled_fu.merge(restored_fu).merge(FollowUps(push=bool(pushed), reset_cache=cache_needed))
        session.commit()

    is_google_published = event_lifecycle.should_google_form_be_published(event, form)
    google_form_sync = (
        (form.google_form_id, is_google_published)
        if form is not None and form.google_form_id and is_google_published != was_google_published
        else None
    )
    return event, follow_ups, google_form_sync

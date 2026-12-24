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

from app.DB import event_days
from app.DB import event_pipeline as pipeline_queries
from app.DB import event_points as points_queries
from app.DB import events as events_queries
from app.DB import forms as form_queries
from app.DB.schema import (
    EventHistoryAction,
    EventPointsRecipient,
    EventRequestLocationScope,
    EventRequestStage,
    Events,
    EventsLocationType,
    EventsStatus,
    FormRegistrationStatus,
    Forms,
    FormType,
)
from app.routers.models import EventDayInput, Form_model, UpdateEventModel, UpdateEventStatus_model, createEvent_model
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


def _sent_days(days: list[EventDayInput]) -> list[event_days.DaySpan]:
    return event_days.check([event_days.DaySpan(day.starts_at, day.ends_at, day.id) for day in days])


def create_full_event(
    session: Session,
    event_data: createEvent_model,
    *,
    responsible_member_id: int,
    created_by: int,
    refuse_closed_days: bool = False,
) -> Events:
    """The event with its days, its form, and what a day pays its department and its attendees.

    ``responsible_member_id`` is who answers for the event, ``created_by`` who is
    creating it now; the same member on ``POST /events/``, often not in the pipeline.
    ``refuse_closed_days`` is for ``POST /events/``; a request's days were checked when it was booked.
    """
    # 1. create event (smart default: accepted-only meeting link when registration is required)
    form_type = FormType(event_data.form_type)
    event_payload = event_data.event
    if "meeting_url_visibility" not in event_payload.model_fields_set:
        event_payload = event_payload.model_copy(
            update={"meeting_url_visibility": "public" if form_type == FormType.NONE else "accepted"}
        )
    days = (
        _sent_days(event_data.days)
        if event_data.days is not None
        else event_days.from_span(event_payload.start_datetime, event_payload.end_datetime)
    )
    if refuse_closed_days:
        # Local import: event_pipeline reaches this module through pipeline_event.
        from app.services import event_pipeline

        event_pipeline.refuse_closed(session, [day.starts_at.date() for day in days])
    new_event = events_queries.create_event(
        session, event_payload, responsible_member_id, created_by, department_id=event_data.department_id, days=days
    )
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

    # 3. what a day pays
    points_queries.set_action(session, new_event.id, EventPointsRecipient.DEPARTMENT, event_data.department_action_id)
    points_queries.set_action(session, new_event.id, EventPointsRecipient.ATTENDEE, event_data.member_action_id)
    logger.info(
        f"Event [{new_event.id}] has [{len(days)}] day(s); department [{event_data.department_id}] is paid for action "
        f"[{event_data.department_action_id}], attendees for [{event_data.member_action_id}]"
    )
    return new_event


def update_full_event(
    session: Session, event_id: int, event_data: UpdateEventModel, caller: Caller
) -> tuple[Events, FollowUps]:
    """Update an event, its days, what they pay, history, and any linked pipeline request.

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
    if event_data.days is None and event_data.event.end_datetime < event_data.event.start_datetime:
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

    def wanted_days(event: Events) -> list[event_days.DaySpan]:
        if event_data.days is not None:
            return _sent_days(event_data.days)
        return event_days.planned(event, event_data.event.start_datetime, event_data.event.end_datetime)

    days = wanted_days(events_queries.get_event_by_id(session, event_id))
    new_start_date, new_end_date = days[0].starts_at.date(), days[-1].starts_at.date()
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
            # Only another request on those days refuses the move; the lockout binds bookings, not edits.
            event_pipeline.check_bookable(
                session, caller, new_start_date, new_end_date, linked_request.id, booking_rules=False
            )

        # Serialize edits, including the first adjustment when no row exists yet.
        # The days are worked out again: another edit may have changed them while this one waited.
        existing = event_days.lock(session, event_id)
        if existing is not None:
            days = wanted_days(existing)
            event_pipeline.refuse_closed(
                session, [day.starts_at.date() for day in days], [day.starts_at.date() for day in existing.days]
            )
        before = event_history.snapshot(existing) if existing else {}
        push_before = push_cases.event_state(existing) if existing else {}
        attendance_before = points_queries.attendance_points(session, event_id)
        if event_data.legacy_status is not None and existing is not None:
            # An old app build sent the old status back: keep the event's own.
            event_data.event.status = existing.status.value
        updated_event = events_queries.update_event(
            session, event_id, event_data.event, days, keep_meeting_url=keep_meeting_url
        )
        assert updated_event != -1, f"Event with id [{event_id}] hit an IntegrityError while updating."

        if updated_event is None:
            logger.error(f"HTTP 404: Event [{event_id}] not found")
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Event not found")
        logger.info(f"Updated Event [{event_id}]: {updated_event.name}")

        # 2. What a day pays, and who runs it. Actions list: first = department action, second = member action
        department_action = event_data.actions[0]
        member_action = event_data.actions[1]
        department_points = points_queries.get(session, event_id, EventPointsRecipient.DEPARTMENT)
        member_points = points_queries.get(session, event_id, EventPointsRecipient.ATTENDEE)
        points_before = {
            "department_action_id": department_points.action_id if department_points else None,
            "member_action_id": member_points.action_id if member_points else None,
            "department_id": updated_event.department_id,
        }
        points_queries.set_action(session, event_id, EventPointsRecipient.DEPARTMENT, department_action.action_id)
        member_points = points_queries.set_action(
            session, event_id, EventPointsRecipient.ATTENDEE, member_action.action_id
        )
        if department_action.department_id is not None:
            updated_event.department_id = department_action.department_id
        if event_data.attendance_points is not None:
            member_points.adjustment = event_data.attendance_points - member_points.base_points
        session.flush()

        changed = event_history.changes(before, event_history.snapshot(updated_event))
        if event_data.attendance_points is not None:
            changed |= event_history.changes(
                {"attendance_points": attendance_before}, {"attendance_points": event_data.attendance_points}
            )
        changed |= event_history.changes(
            points_before,
            {
                "department_action_id": department_action.action_id,
                "member_action_id": member_action.action_id,
                "department_id": updated_event.department_id,
            },
        )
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
                event.days[0].starts_at.date(),
                event.days[-1].starts_at.date(),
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

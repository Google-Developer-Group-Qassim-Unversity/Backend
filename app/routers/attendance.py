import logging
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status, Query
from fastapi_clerk_auth import HTTPAuthorizationCredentials
from typing import Literal, Annotated
from sqlalchemy.orm import Session
from app.DB import (
    events as events_queries,
    forms as form_queries,
    submissions as submission_queries,
    attendances as attendance_queries,
    event_days,
    event_points as points_queries,
    members as member_queries,
)

from app.DB.schema import AttendanceMethod, EventDays, Events, EventsStatus
from app.DB.wallet import get_public_profile_by_uuid
from app.routers.member_account_models import CodedErrorResponse
from app.routers.models import (
    CheckInResponse,
    EventAttendanceResponse,
    ManualAttendanceRequest,
    ScanAttendanceRequest,
    ScanAttendanceResponse,
    BackfillAttendanceRequest,
    BackfillFailure_model,
    BackfillAttendanceResponse,
)
from app.config import config
from app.leaderboard_cache import refresh_attendance_points_cache
from app.exceptions import (
    AlreadyCheckedIn,
    AttendanceTokenAbsent,
    AttendanceTokenError,
    CardSignatureInvalid,
    CardSignatureRequired,
    CheckInEventNotPublished,
    CheckInNotAccepted,
    CheckInNotRegistered,
    CheckInOutsideEventDates,
    MemberNotFound,
)
from app.DB.schema import EventHistoryAction
from app.services import event_history
from app.services.card_qr import verify_card_signature
from app.helpers import CurrentMember, validate_attendance_token, resolve_member, optional_clerk_guard
from datetime import datetime
from app.dependencies import DB

from app.routers.responses import CountsResponse
from app.services.permissions.catalogue import Perm
from app.services.permissions.dependencies import CurrentAccess
from app.services.permissions.guards import Require
from app.services.permissions.departments import event_departments
from app.services.push import cases as push_cases
from app.services.push import delivery as push_delivery
from app.services.push import triggers as push_triggers


logger = logging.getLogger(__name__)


router = APIRouter(prefix="/attendance", tags=["Attendance"])


def _published_event(session: Session, event_id: int) -> Events:
    event = events_queries.get_event_by_id(session, event_id)
    if event.status != EventsStatus.PUBLISHED:
        raise CheckInEventNotPublished()
    return event


def _day_by_number(event: Events, number: int, status_code: int = status.HTTP_400_BAD_REQUEST) -> EventDays:
    """The day a shipped iOS build means by ``day`` (event_days.by_calendar_number)."""
    day = event_days.by_calendar_number(event, number)
    if day is None:
        raise HTTPException(
            status_code=status_code, detail=f"Day {number} is out of range. Event has {len(event.days)} day(s)."
        )
    return day


def _requested_day(event: Events, event_day_id: str | None, number: int | None) -> EventDays | None:
    """The day a request names, by its id or by a shipped iOS build's number. None: it names none."""
    if event_day_id is not None:
        return event_days.by_id(event, event_day_id)
    return _day_by_number(event, number) if number is not None else None


def _history_days(event: Events, days: list[EventDays]) -> dict[str, list]:
    """The days an attendance change was for. ``days`` holds the numbers shipped iOS builds read."""
    return {
        "dates": [day.starts_at.date().isoformat() for day in days],
        "days": [event_days.calendar_number(event, day) for day in days],
    }


@router.post(
    "/{event_id:int}",
    status_code=status.HTTP_200_OK,
    response_model=CheckInResponse,
    responses={
        400: {
            "model": CodedErrorResponse,
            "description": "token_absent, token_malformed, token_event_mismatch, token_bad_algorithm, "
            "token_missing_claim, token_invalid, event_not_published, outside_event_dates, already_checked_in, not_registered, not_accepted",
        },
        401: {"model": CodedErrorResponse, "description": "token_expired, token_not_yet_valid, token_bad_signature"},
    },
)
def mark_attendance(
    event_id: int,
    member: CurrentMember,
    session: DB,
    token: Annotated[str | None, Query(description="Optional attendance token for QR code links")] = None,
):
    if token:
        logger.info(f"validating attendance token for event [{event_id}]")
        try:
            token_result = validate_attendance_token(token, event_id)
            logger.info(f"Token validated successfully for event [{event_id}]")
        except AttendanceTokenError as e:
            # warning, not error: a student with an expired or truncated link is
            # an expected outcome of handing links to humans, not a fault in this
            # service. Logged at ERROR these drowned the Sentry error quota - 681
            # of 1045 events in one week - and took the real bugs down with them.
            # The actor is already on the line; see app/logging_config.py.
            logger.warning(f"Token validation failed for event [{event_id}] code [{e.code}] reason: '{e.detail}'")
            raise
    else:
        logger.info(f"No attendance token provided by member [{member.id}] for event [{event_id}]")
        raise AttendanceTokenAbsent()

    token_claims = token_result["payload"]
    require_registration = token_claims.get("requireAttendanceRegistration", True)

    # id as well as uni_id: members who sign up with Google never enter a uni_id,
    # and a failed check-in has to be attributable to be backfilled
    logger.info(f"Marking attendance for member [{member.id}] [{member.name}] with uni_id [{member.uni_id}]")

    event = _published_event(session, event_id)
    logger.info(f"Attendace for event [{event.name}] for member [{member.name}]")

    day = event_days.at(event, datetime.now())
    if day is None:
        raise CheckInOutsideEventDates()
    if member.id in attendance_queries.member_ids_on_day(session, day.id):
        logger.info(f"Member [{member.id}] has already marked attendance for [{day.starts_at.date()}]")
        raise AlreadyCheckedIn()

    # 3. get form registration type
    form = form_queries.get_form_by_event_id(session, event_id)
    if not form:
        logger.error(Exception(f"HTTP 500: Form for event [{event_id}] not found!!"))
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR)
    logger.info(f"Form found: [{form.id}] of type [{form.form_type}]")
    form_type = form.form_type

    if form_type == "google" or form_type == "registration":
        logger.info(
            f"Form type is google or registration, checking submissions for member [{member.id}] and form [{form.id}]"
        )
        if require_registration:
            submissions = submission_queries.get_submission_by_form_and_member(session, form.id, member.id)
            if not submissions:
                logger.warning(f"Member has not submitted the form [{form.id}] for event [{event_id}]")
                raise CheckInNotRegistered()
            if submissions.is_accepted == 0:
                logger.warning(f"Member has not been accepted to the event [{event.name}]")
                raise CheckInNotAccepted()

    if attendance_queries.record(session, day, member.id, AttendanceMethod.QR) is None:
        raise AlreadyCheckedIn()  # the same member, twice at once
    logger.info(f"Member [{member.id}] attended [{day.starts_at.date()}] of event [{event.name}]")

    points = points_queries.attendance_points(session, event_id) or 0
    session.commit()
    refresh_attendance_points_cache()
    return CheckInResponse(
        status="marked", event_id=event.id, day=event.days.index(day) + 1, total_days=len(event.days), points=points
    )


@router.post(
    "/{event_id}/backfill",
    status_code=status.HTTP_200_OK,
    response_model=BackfillAttendanceResponse,
    dependencies=[Depends(Require(Perm.ATTENDANCE_BACKFILL, event_departments))],
)
def backfill_attendance(
    event_id: int,
    request: BackfillAttendanceRequest,
    session: DB,
    actor: CurrentMember,
    background_tasks: BackgroundTasks,
):

    logger.info(f"Backfill attendance for event [{event_id}], {len(request.members)} members")

    event = _published_event(session, event_id)
    day = _requested_day(event, request.event_day_id, request.day)
    if day is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="'event_day_id' must be provided")

    created_count = 0
    existing_count = 0
    already_attended_count = 0
    marked: list[dict] = []
    failed: list[BackfillFailure_model] = []

    for member_data in request.members:
        try:
            if member_data.uni_id is None:
                raise MemberNotFound(member_data.name)
            member = member_queries.get_member_by_uni_id(session, member_data.uni_id)
            existing_count += 1
        except MemberNotFound:
            email_taken = (
                member_data.email is not None
                and member_queries.get_member_by_email_or_none(session, str(member_data.email)) is not None
            )
            member = None if email_taken else member_queries.create_member(session, member_data)
            if member is None:
                logger.warning(f"Backfill: no member for uni_id [{member_data.uni_id}], email taken: {email_taken}")
                failed.append(
                    BackfillFailure_model(
                        name=member_data.name,
                        uni_id=member_data.uni_id,
                        reason="email_taken" if email_taken else "not_created",
                    )
                )
                continue
            created_count += 1
            logger.info(f"Created new member [{member.name}] with uni_id [{member.uni_id}]")

        if attendance_queries.record(session, day, member.id, AttendanceMethod.IMPORT, actor.id) is None:
            already_attended_count += 1
            continue
        push_triggers.attendance_recorded(session, event, day, member.id)
        marked.append({"member_id": member.id, "name": member.name})

    if marked:
        event_history.record(
            session,
            event,
            EventHistoryAction.ATTENDANCE_BACKFILLED,
            actor,
            {**_history_days(event, [day]), "members": marked, "new_members": created_count},
        )
        push_cases.attendance_added(session, event, [row["member_id"] for row in marked])
    session.commit()
    if marked:
        refresh_attendance_points_cache()
    background_tasks.add_task(push_delivery.kick)
    return BackfillAttendanceResponse(
        created_count=created_count,
        existing_count=existing_count,
        already_attended_count=already_attended_count,
        marked_count=len(marked),
        attendance_date=day.starts_at,
        event_day_id=day.id,
        failed=failed,
    )


@router.get("/{event_id:int}", status_code=status.HTTP_200_OK, response_model=EventAttendanceResponse)
def get_event_attendance(
    event_id: int,
    session: DB,
    access: CurrentAccess,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(optional_clerk_guard)] = None,
    type: Annotated[
        Literal["count", "detailed", "me"],
        Query(description="Type of attendance data: 'count' (public), 'detailed' (admin), 'me' (authenticated user)"),
    ] = "count",
    day: Annotated[
        int | Literal["all", "exclusive_all"],
        Query(
            description="'all' (any day), 'exclusive_all' (only those who attended every day), or the Nth calendar date "
            "from the first day (shipped iOS builds; use event_day_id)"
        ),
    ] = "all",
    event_day_id: Annotated[str | None, Query(description="Only this day of the event")] = None,
):
    event = events_queries.get_event_by_id(session, event_id)

    if event_day_id is not None:
        only = event_days.by_id(event, event_day_id)
    else:
        only = _day_by_number(event, day, status.HTTP_404_NOT_FOUND) if isinstance(day, int) else None
    every_day = event_day_id is None and day == "exclusive_all"

    if type == "count":
        attendance = attendance_queries.for_event(session, event, only, every_day=every_day)
        return EventAttendanceResponse(attendance_count=len(attendance), attendance=None)

    if type == "detailed":
        access.require(Perm.EVENTS_VIEW)
        attendance = attendance_queries.for_event(session, event, only, every_day=every_day)
        return EventAttendanceResponse(attendance_count=len(attendance), attendance=attendance)

    if type == "me":
        if not credentials:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
        member = resolve_member(session, credentials)
        session.commit()
        attendance = attendance_queries.for_event(session, event, only, every_day=every_day)
        member_attendance = [a for a in attendance if a.Member.id == member.id]
        return EventAttendanceResponse(attendance_count=len(member_attendance), attendance=member_attendance)

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid type '{type}'. Must be 'count', 'detailed', or 'me'."
    )


def _manual_days(event: Events, request: ManualAttendanceRequest) -> list[EventDays]:
    """The days staff mark or remove. An id that is not one of the event's is refused.

    A number on no day is skipped, as shipped iOS builds expect: they count the dates between separate days too.
    """
    if request.event_day_ids:
        return [event_days.by_id(event, day_id) for day_id in dict.fromkeys(request.event_day_ids)]
    numbers = request.days or ([request.day] if request.day is not None else [])
    if not numbers:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="'event_day_ids' must be provided")
    found = (event_days.by_calendar_number(event, number) for number in dict.fromkeys(numbers))
    return [day for day in found if day is not None]


@router.post(
    "/{event_id}/manual",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(Require(Perm.ATTENDANCE_TAKE, event_departments))],
    response_model=CountsResponse,
)
def mark_attendance_manual(
    event_id: int,
    request: ManualAttendanceRequest,
    session: DB,
    actor: CurrentMember,
    background_tasks: BackgroundTasks,
):
    logger.info(f"Manual attendance for event [{event_id}], members {request.member_ids}")

    event = _published_event(session, event_id)
    days = _manual_days(event, request)

    success_count = 0
    failed_count = 0
    marked: list[dict] = []

    for member_id in request.member_ids:
        try:
            member = member_queries.get_member_by_id(session, member_id)
        except MemberNotFound:
            logger.error(f"Member with ID [{member_id}] not found, skipping")
            failed_count += 1
            continue

        new_days = [
            day
            for day in days
            if attendance_queries.record(session, day, member.id, AttendanceMethod.MANUAL, actor.id) is not None
        ]
        for day in new_days:
            push_triggers.attendance_recorded(session, event, day, member.id)
        if new_days:
            success_count += 1
            marked.append({"member_id": member.id, "name": member.name})
        else:
            failed_count += 1

    if marked:
        event_history.record(
            session,
            event,
            EventHistoryAction.ATTENDANCE_MARKED,
            actor,
            {**_history_days(event, days), "members": marked},
        )
        push_cases.attendance_added(session, event, [row["member_id"] for row in marked])
    session.commit()
    if marked:
        refresh_attendance_points_cache()
    background_tasks.add_task(push_delivery.kick)
    return {"success": success_count, "failed": failed_count}


def _check_card_signature(request: ScanAttendanceRequest) -> None:
    if request.sig is not None:
        if verify_card_signature(request.uuid, request.sig) == "invalid":
            logger.warning(f"Scan attendance: card signature does not match uuid [{request.uuid}]")
            raise CardSignatureInvalid()
        return
    if config.ATTENDANCE_REQUIRE_CARD_SIGNATURE:
        if not config.CARD_QR_SECRET:
            # Cards cannot be signed without the secret; refusing every scan would close the door instead.
            logger.warning("ATTENDANCE_REQUIRE_CARD_SIGNATURE is on but CARD_QR_SECRET is not set; not enforced")
            return
        logger.info(f"Scan attendance: unsigned card QR for uuid [{request.uuid}] refused")
        raise CardSignatureRequired()


@router.post(
    "/{event_id}/scan",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(Require(Perm.ATTENDANCE_TAKE, event_departments))],
    response_model=ScanAttendanceResponse,
    responses={403: {"model": CodedErrorResponse, "description": "card_signature_invalid, card_signature_required"}},
)
def scan_attendance(
    event_id: int, request: ScanAttendanceRequest, session: DB, actor: CurrentMember, background_tasks: BackgroundTasks
):
    """Marks attendance from a member's wallet-card QR (`/p/{uuid}?s={sig}`), scanned by an admin.

    A ``sig`` is checked when one is sent (app/services/card_qr.py); a card
    without one passes until ATTENDANCE_REQUIRE_CARD_SIGNATURE is turned on.
    """
    logger.info(f"Scan attendance for event [{event_id}], uuid [{request.uuid}]")
    _check_card_signature(request)

    result = get_public_profile_by_uuid(session, request.uuid)
    if not result:
        logger.info(f"Scan attendance: no member found for uuid [{request.uuid}]")
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found")

    member, _profile, _is_admin = result

    event = _published_event(session, event_id)
    day = _requested_day(event, request.event_day_id, request.day) or event_days.at(event, datetime.now())
    if day is None:
        raise CheckInOutsideEventDates()

    row = attendance_queries.record(session, day, member.id, AttendanceMethod.CARD, actor.id)
    if row is None:
        logger.info(f"Scan attendance: member [{member.name}] already marked for event [{event.name}]")
        return ScanAttendanceResponse(
            status="already_marked",
            member_id=member.id,
            member_name=member.name,
            uni_id=member.uni_id,
            event_day_id=day.id,
        )

    push_triggers.attendance_recorded(session, event, day, member.id)
    push_cases.attendance_added(session, event, [member.id])
    event_history.record(
        session,
        event,
        EventHistoryAction.ATTENDANCE_SCANNED,
        actor,
        {**_history_days(event, [day]), "members": [{"member_id": member.id, "name": member.name}]},
    )
    session.commit()
    refresh_attendance_points_cache()
    background_tasks.add_task(push_delivery.kick)
    logger.info(f"Scan attendance: marked member [{member.name}] for event [{event.name}]")
    return ScanAttendanceResponse(
        status="marked", member_id=member.id, member_name=member.name, uni_id=member.uni_id, event_day_id=day.id
    )


@router.delete(
    "/{event_id}/manual",
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(Require(Perm.ATTENDANCE_TAKE, event_departments))],
    response_model=CountsResponse,
)
def remove_attendance_manual(event_id: int, request: ManualAttendanceRequest, session: DB, actor: CurrentMember):
    logger.info(f"Remove attendance for event [{event_id}], members {request.member_ids}")

    event = events_queries.get_event_by_id(session, event_id)
    days = _manual_days(event, request)
    if not days:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The event is not on that day.")

    success_count = 0
    failed_count = 0
    removed: list[dict] = []

    for member_id in request.member_ids:
        try:
            member = member_queries.get_member_by_id(session, member_id)
        except MemberNotFound:
            failed_count += 1
            continue

        gone = [day for day in days if attendance_queries.remove(session, day, member.id)]
        if gone:
            success_count += 1
            removed.append({"member_id": member.id, "name": member.name})
        else:
            failed_count += 1

    if removed:
        event_history.record(
            session,
            event,
            EventHistoryAction.ATTENDANCE_REMOVED,
            actor,
            {**_history_days(event, days), "members": removed},
        )
    session.commit()
    if removed:
        refresh_attendance_points_cache()
    return {"success": success_count, "failed": failed_count}

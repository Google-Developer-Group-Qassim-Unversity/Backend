"""Member feedback on event attendance routes (GDG-26)."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import Field

from app.DB import attendance_feedback as feedback_queries, attendances as attendance_queries, events as events_queries
from app.dependencies import DB
from app.helpers import CurrentMember
from app.routers.models import BaseClassModel
from app.services.permissions.catalogue import Perm
from app.services.permissions.departments import event_departments
from app.services.permissions.guards import Require

router = APIRouter(prefix="/attendance", tags=["Attendance Feedback"])


class SubmitAttendanceFeedbackRequest(BaseClassModel):
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=2000)


class AttendanceFeedbackResponse(BaseClassModel):
    id: str
    event_id: int
    member_id: int
    rating: int
    comment: str | None = None
    created_at: datetime
    updated_at: datetime


class EventFeedbackItemResponse(BaseClassModel):
    id: str
    member_id: int
    member_name: str
    rating: int
    comment: str | None = None
    created_at: datetime
    updated_at: datetime


class EventFeedbackSummaryResponse(BaseClassModel):
    event_id: int
    count: int
    average_rating: float | None = None
    rating_distribution: dict[str, int]
    items: list[EventFeedbackItemResponse]


@router.put("/{event_id:int}/feedback", status_code=status.HTTP_200_OK, response_model=AttendanceFeedbackResponse)
def submit_attendance_feedback(
    event_id: int, payload: SubmitAttendanceFeedbackRequest, member: CurrentMember, session: DB
):
    """Create or update the signed-in member's feedback for an event they attended."""
    events_queries.get_event_by_id(session, event_id)
    if not attendance_queries.has_attended(session, event_id, member.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="You must have attended this event to submit feedback"
        )

    feedback = feedback_queries.upsert_member_feedback(session, event_id, member.id, payload.rating, payload.comment)
    session.commit()
    session.refresh(feedback)
    return AttendanceFeedbackResponse(
        id=feedback.id,
        event_id=feedback.event_id,
        member_id=feedback.member_id,
        rating=feedback.rating,
        comment=feedback.comment,
        created_at=feedback.created_at,
        updated_at=feedback.updated_at,
    )


@router.get("/{event_id:int}/feedback/me", status_code=status.HTTP_200_OK, response_model=AttendanceFeedbackResponse)
def get_my_attendance_feedback(event_id: int, member: CurrentMember, session: DB):
    """Return the signed-in member's feedback for ``event_id``, or 404 if not submitted yet."""
    events_queries.get_event_by_id(session, event_id)
    feedback = feedback_queries.get_member_feedback(session, event_id, member.id)
    if feedback is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Feedback not found")
    return AttendanceFeedbackResponse(
        id=feedback.id,
        event_id=feedback.event_id,
        member_id=feedback.member_id,
        rating=feedback.rating,
        comment=feedback.comment,
        created_at=feedback.created_at,
        updated_at=feedback.updated_at,
    )


@router.get(
    "/{event_id:int}/feedback",
    status_code=status.HTTP_200_OK,
    response_model=EventFeedbackSummaryResponse,
    dependencies=[Depends(Require(Perm.ATTENDANCE_FEEDBACK_VIEW, event_departments))],
)
def list_event_attendance_feedback(event_id: int, session: DB):
    """Summary metrics and member feedback entries for an event."""
    events_queries.get_event_by_id(session, event_id)
    rows = feedback_queries.list_event_feedback(session, event_id)
    distribution = {str(star): 0 for star in range(1, 6)}
    total = 0
    for row in rows:
        rating = int(row["rating"])
        distribution[str(rating)] = distribution.get(str(rating), 0) + 1
        total += rating
    count = len(rows)
    average = round(total / count, 2) if count > 0 else None
    return EventFeedbackSummaryResponse(
        event_id=event_id,
        count=count,
        average_rating=average,
        rating_distribution=distribution,
        items=[EventFeedbackItemResponse.model_validate(row) for row in rows],
    )

"""Event-scoped applicant recommendations (GDG-41)."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import Field

from app.DB import events as events_queries, members as members_queries, recommendations as rec_queries
from app.dependencies import DB
from app.helpers import CurrentMember
from app.routers.models import BaseClassModel
from app.routers.responses import MessageResponse
from app.services.permissions.catalogue import Perm
from app.services.permissions.departments import event_departments
from app.services.permissions.guards import Require

router = APIRouter(prefix="/events", tags=["Recommendations"])


class CreateRecommendationRequest(BaseClassModel):
    member_id: int
    note: str | None = Field(default=None, max_length=300)


class EventRecommendationResponse(BaseClassModel):
    id: str
    event_id: int
    member_id: int
    member_name: str
    recommended_by_id: int
    recommended_by_name: str
    note: str | None = None
    created_at: datetime


@router.get(
    "/{event_id:int}/recommendations",
    status_code=status.HTTP_200_OK,
    response_model=list[EventRecommendationResponse],
    dependencies=[Depends(Require(Perm.SUBMISSIONS_REVIEW, event_departments))],
)
def list_event_recommendations(event_id: int, session: DB):
    events_queries.get_event_by_id(session, event_id)
    rows = rec_queries.get_event_recommendations(session, event_id)
    return [EventRecommendationResponse.model_validate(r) for r in rows]


@router.post(
    "/{event_id:int}/recommendations",
    status_code=status.HTTP_201_CREATED,
    response_model=EventRecommendationResponse,
    dependencies=[Depends(Require(Perm.SUBMISSIONS_RECOMMEND))],
)
def recommend_applicant(event_id: int, payload: CreateRecommendationRequest, actor: CurrentMember, session: DB):
    events_queries.get_event_by_id(session, event_id)
    member = members_queries.get_member_by_id(session, payload.member_id)

    existing = rec_queries.get_recommendation(session, event_id, member.id, actor.id)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="You have already recommended this member for this event"
        )

    rec = rec_queries.create_recommendation(session, event_id, member.id, actor.id, payload.note)
    session.commit()
    session.refresh(rec)
    return EventRecommendationResponse(
        id=rec.id,
        event_id=rec.event_id,
        member_id=member.id,
        member_name=member.name,
        recommended_by_id=actor.id,
        recommended_by_name=actor.name,
        note=rec.note,
        created_at=rec.created_at,
    )


@router.delete(
    "/{event_id:int}/recommendations/{member_id:int}",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
    dependencies=[Depends(Require(Perm.SUBMISSIONS_RECOMMEND))],
)
def unrecommend_applicant(event_id: int, member_id: int, actor: CurrentMember, session: DB):
    events_queries.get_event_by_id(session, event_id)
    rec = rec_queries.get_recommendation(session, event_id, member_id, actor.id)
    if rec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recommendation not found")
    rec_queries.delete_recommendation(session, rec)
    session.commit()
    return {"message": "Recommendation removed"}

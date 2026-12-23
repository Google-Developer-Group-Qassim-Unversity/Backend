"""Point request workflow: staff request points, reviewers approve or reject (GDG-36)."""

from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import Field, field_validator, model_validator
from sqlalchemy.orm import Session

from app.DB import (
    actions as actions_queries,
    bonuses as bonuses_queries,
    departments as departments_queries,
    events as events_queries,
    members as members_queries,
    point_requests as pr_queries,
)
from app.DB.schema import Actions, BonusRecipientType, PointRequests, PointRequestStatus
from app.dependencies import DB
from app.helpers import CurrentMember
from app.leaderboard_cache import refresh_attendance_points_cache
from app.routers.models import BaseClassModel
from app.routers.responses import MessageResponse
from app.semesters import CLUB_TIMEZONE, resolve_semester, semester_for_event
from app.services.permissions.catalogue import Perm
from app.services.permissions.dependencies import CurrentAccess
from app.services.permissions.guards import Require, RequireAny
from app.services.push import delivery as push_delivery
from app.services.push import triggers as push_triggers

router = APIRouter(prefix="/point-requests", tags=["Point Requests"])


def _normalize_local_datetime(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(CLUB_TIMEZONE).replace(tzinfo=None)


class CreatePointRequestBody(BaseClassModel):
    title: str = Field(min_length=1, max_length=150)
    reason: str | None = Field(default=None, max_length=2000)
    recipient_type: Literal["member", "department"]
    points: int = Field(ge=-10000, le=10000)
    source_action_id: int | None = None
    points_override: bool = False
    label_en: str | None = Field(default=None, max_length=150)
    label_ar: str | None = Field(default=None, max_length=150)
    event_id: int | None = None
    semester_id: str | None = None
    given_at: datetime | None = None
    is_public: bool = True
    member_ids: list[int] = Field(default_factory=list)
    department_ids: list[int] = Field(default_factory=list)

    @field_validator("points")
    @classmethod
    def _nonzero_points(cls, value: int) -> int:
        if value == 0:
            raise ValueError("points must not be zero")
        return value

    @field_validator("title")
    @classmethod
    def _strip_title(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("title must not be empty")
        return stripped

    @field_validator("given_at")
    @classmethod
    def _norm_given_at(cls, value: datetime | None) -> datetime | None:
        return _normalize_local_datetime(value)

    @model_validator(mode="after")
    def _validate_recipients(self) -> "CreatePointRequestBody":
        if self.recipient_type == "member":
            if not self.member_ids:
                raise ValueError("member_ids must not be empty for a member request")
            if self.department_ids:
                raise ValueError("department_ids must be empty for a member request")
        else:
            if not self.department_ids:
                raise ValueError("department_ids must not be empty for a department request")
            if self.member_ids:
                raise ValueError("member_ids must be empty for a department request")
        return self


class ReviewPointRequestBody(BaseClassModel):
    review_note: str | None = Field(default=None, max_length=500)


class PointRequestResponse(BaseClassModel):
    id: str
    title: str
    reason: str | None = None
    recipient_type: Literal["member", "department"]
    points: int = Field(ge=-10000, le=10000)
    source_action_id: int | None = None
    label_en: str | None = None
    label_ar: str | None = None
    event_id: int | None = None
    semester_id: str
    given_at: datetime
    is_public: bool
    status: Literal["pending", "approved", "rejected"]
    requested_by_id: int
    requested_by_name: str
    reviewed_by_id: int | None = None
    reviewed_by_name: str | None = None
    review_note: str | None = None
    bonus_id: str | None = None
    member_ids: list[int]
    department_ids: list[int]
    created_at: datetime
    reviewed_at: datetime | None = None


def _serialize(req: PointRequests) -> PointRequestResponse:
    member_ids = sorted(r.member_id for r in req.recipients if r.member_id is not None)
    department_ids = sorted(r.department_id for r in req.recipients if r.department_id is not None)
    return PointRequestResponse(
        id=req.id,
        title=req.title,
        reason=req.reason,
        recipient_type=req.recipient_type.value,
        points=int(req.points),
        source_action_id=req.source_action_id,
        label_en=req.label_en,
        label_ar=req.label_ar,
        event_id=req.event_id,
        semester_id=req.semester_id,
        given_at=req.given_at,
        is_public=bool(req.is_public),
        status=req.status.value,
        requested_by_id=req.requested_by,
        requested_by_name=req.requester.name if req.requester else "",
        reviewed_by_id=req.reviewed_by,
        reviewed_by_name=req.reviewer.name if req.reviewer else None,
        review_note=req.review_note,
        bonus_id=req.bonus_id,
        member_ids=member_ids,
        department_ids=department_ids,
        created_at=req.created_at,
        reviewed_at=req.reviewed_at,
    )


def _resolve_fields(session: Session, body: CreatePointRequestBody) -> tuple[int, int | None, str | None, str | None]:
    if body.source_action_id is not None:
        action: Actions | None = actions_queries.get_action_by_id(session, body.source_action_id)
        if action is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"Action with id {body.source_action_id} not found"
            )
        return (
            body.points if body.points_override else int(action.points),
            action.id,
            (body.label_en or action.action_name).strip() or None,
            (body.label_ar or action.ar_action_name).strip() or None,
        )
    label_en = body.label_en.strip() if body.label_en and body.label_en.strip() else None
    label_ar = body.label_ar.strip() if body.label_ar and body.label_ar.strip() else None
    if label_en is not None and label_ar is None:
        label_ar = label_en
    elif label_ar is not None and label_en is None:
        label_en = label_ar
    return body.points, None, label_en, label_ar


def _validate_recipients(session: Session, body: CreatePointRequestBody) -> None:
    if body.recipient_type == "member":
        for member_id in dict.fromkeys(body.member_ids):
            members_queries.get_member_by_id(session, member_id)
    else:
        for dept_id in dict.fromkeys(body.department_ids):
            if departments_queries.get_department_by_id(session, dept_id) is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail=f"Department with id {dept_id} not found"
                )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=PointRequestResponse,
    dependencies=[Depends(Require(Perm.POINTS_REQUEST))],
)
def create_point_request(body: CreatePointRequestBody, actor: CurrentMember, session: DB):
    _validate_recipients(session, body)
    points, source_action_id, label_en, label_ar = _resolve_fields(session, body)

    given_at = body.given_at or datetime.now(CLUB_TIMEZONE).replace(tzinfo=None)
    if body.event_id is not None:
        event = events_queries.get_event_by_id(session, body.event_id)
        semester_id = event.semester_id
    else:
        semester_id = semester_for_event(session, given_at, body.semester_id).id

    recipient_type = BonusRecipientType(body.recipient_type)
    recipient_ids = body.member_ids if recipient_type == BonusRecipientType.MEMBER else body.department_ids
    reason = body.reason.strip() if body.reason and body.reason.strip() else None

    req = pr_queries.create_point_request(
        session,
        title=body.title,
        reason=reason,
        recipient_type=recipient_type,
        points=points,
        source_action_id=source_action_id,
        label_en=label_en,
        label_ar=label_ar,
        event_id=body.event_id,
        semester_id=semester_id,
        given_at=given_at,
        is_public=body.is_public,
        requested_by=actor.id,
        recipient_ids=recipient_ids,
    )
    session.commit()
    loaded = pr_queries.get_point_request_by_id(session, req.id)
    assert loaded is not None
    return _serialize(loaded)


@router.get(
    "",
    status_code=status.HTTP_200_OK,
    response_model=list[PointRequestResponse],
    dependencies=[Depends(RequireAny(Perm.POINTS_REQUEST, Perm.POINTS_REQUEST_REVIEW))],
)
def list_point_requests(
    session: DB,
    actor: CurrentMember,
    access: CurrentAccess,
    status_filter: Annotated[Literal["pending", "approved", "rejected"] | None, Query(alias="status")] = None,
    semester: Annotated[int | None, Query()] = None,
    mine: Annotated[bool, Query()] = False,
):
    can_review = access.can(Perm.POINTS_REQUEST_REVIEW)
    requested_by = actor.id if (mine or not can_review) else None
    semester_id = resolve_semester(session, semester).id if semester is not None else None
    st = PointRequestStatus(status_filter) if status_filter is not None else None

    rows = pr_queries.list_point_requests(session, status=st, semester_id=semester_id, requested_by=requested_by)
    return [_serialize(r) for r in rows]


@router.get(
    "/{request_id}",
    status_code=status.HTTP_200_OK,
    response_model=PointRequestResponse,
    dependencies=[Depends(RequireAny(Perm.POINTS_REQUEST, Perm.POINTS_REQUEST_REVIEW))],
)
def get_point_request(request_id: str, session: DB, actor: CurrentMember, access: CurrentAccess):
    req = pr_queries.get_point_request_by_id(session, request_id)
    if req is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Point request not found")
    if req.requested_by != actor.id and not access.can(Perm.POINTS_REQUEST_REVIEW):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cannot view another member's point request")
    return _serialize(req)


@router.post(
    "/{request_id}/approve",
    status_code=status.HTTP_200_OK,
    response_model=PointRequestResponse,
    dependencies=[Depends(Require(Perm.POINTS_REQUEST_REVIEW))],
)
def approve_point_request(
    request_id: str,
    actor: CurrentMember,
    session: DB,
    background_tasks: BackgroundTasks,
    body: ReviewPointRequestBody | None = None,
):
    req = pr_queries.get_point_request_by_id(session, request_id, for_update=True)
    if req is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Point request not found")
    if req.status != PointRequestStatus.PENDING:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Point request is already {req.status.value}")

    semester_id = req.semester_id
    if req.event_id is not None:
        event = events_queries.get_event_by_id(session, req.event_id)
        semester_id = event.semester_id
        req.semester_id = semester_id

    bonus = bonuses_queries.create_bonus(
        session,
        title=req.title,
        semester_id=semester_id,
        given_at=req.given_at,
        is_public=bool(req.is_public),
        event_id=req.event_id,
        created_by=actor.id,
    )
    grant = bonuses_queries.create_bonus_grant(
        session,
        bonus_id=bonus.id,
        recipient_type=req.recipient_type,
        points=int(req.points),
        source_action_id=req.source_action_id,
        label_en=req.label_en,
        label_ar=req.label_ar,
    )
    recipient_ids = (
        [r.member_id for r in req.recipients if r.member_id is not None]
        if req.recipient_type == BonusRecipientType.MEMBER
        else [r.department_id for r in req.recipients if r.department_id is not None]
    )
    added = bonuses_queries.set_grant_recipients(session, grant, recipient_ids)
    pushed = False
    if req.recipient_type == BonusRecipientType.MEMBER and added:
        pushed = push_triggers.bonus_points_given(session, bonus, grant, added) > 0

    note = body.review_note.strip() if body and body.review_note and body.review_note.strip() else None
    req.status = PointRequestStatus.APPROVED
    req.reviewed_by = actor.id
    req.review_note = note
    req.bonus_id = bonus.id
    req.reviewed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    session.commit()

    refresh_attendance_points_cache()
    if pushed:
        background_tasks.add_task(push_delivery.kick)

    loaded = pr_queries.get_point_request_by_id(session, req.id)
    assert loaded is not None
    return _serialize(loaded)


@router.post(
    "/{request_id}/reject",
    status_code=status.HTTP_200_OK,
    response_model=PointRequestResponse,
    dependencies=[Depends(Require(Perm.POINTS_REQUEST_REVIEW))],
)
def reject_point_request(
    request_id: str, actor: CurrentMember, session: DB, body: ReviewPointRequestBody | None = None
):
    req = pr_queries.get_point_request_by_id(session, request_id, for_update=True)
    if req is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Point request not found")
    if req.status != PointRequestStatus.PENDING:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Point request is already {req.status.value}")

    note = body.review_note.strip() if body and body.review_note and body.review_note.strip() else None
    req.status = PointRequestStatus.REJECTED
    req.reviewed_by = actor.id
    req.review_note = note
    req.reviewed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    session.commit()

    loaded = pr_queries.get_point_request_by_id(session, req.id)
    assert loaded is not None
    return _serialize(loaded)


@router.delete(
    "/{request_id}",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
    dependencies=[Depends(RequireAny(Perm.POINTS_REQUEST, Perm.POINTS_REQUEST_REVIEW))],
)
def delete_point_request(request_id: str, actor: CurrentMember, access: CurrentAccess, session: DB):
    req = pr_queries.get_point_request_by_id(session, request_id, for_update=True)
    if req is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Point request not found")
    if req.requested_by != actor.id and not access.can(Perm.POINTS_REQUEST_REVIEW):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Cannot delete another member's point request"
        )
    if req.status != PointRequestStatus.PENDING:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=f"Cannot withdraw a request that is already {req.status.value}"
        )
    pr_queries.delete_point_request(session, req)
    session.commit()
    return {"message": "Point request withdrawn"}

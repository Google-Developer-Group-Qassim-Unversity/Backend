"""Monthly targets (GDG-59): a super admin gives each department 0 to 50 points a month.

Each month's targets are grants on one hidden bonus (``monthly_targets`` points
at it), so they count in the department totals without a line in public history.
The bonus is dated the month's last day, or now while the month is still running,
and belongs to the semester that had started by then.

The page also shows what each department earned that month from delivery
points (``app/services/pipeline_kpi.py``), counted by the event's start date.
"""

import logging
from calendar import monthrange
from datetime import UTC, date, datetime, time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.DB import bonuses as bonuses_queries
from app.DB.departments import get_semester_departments
from app.DB.schema import (
    BonusGrantRecipients,
    BonusGrants,
    BonusRecipientType,
    EventRequests,
    EventRequestStage,
    Events,
    MonthlyTargets,
    Semesters,
)
from app.DB import semesters as semesters_queries
from app.dependencies import DB
from app.helpers import CurrentMember
from app.leaderboard_cache import refresh_attendance_points_cache
from app.routers.models import BaseClassModel
from app.routers.pipeline_models import PersonRef
from app.routers.pipeline_requests import person
from app.semesters import CLUB_TIMEZONE
from app.services import event_pipeline_clock as clock
from app.services.permissions.catalogue import Perm
from app.services.permissions.guards import Require

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/kpi", tags=["kpi"], dependencies=[Depends(Require(Perm.KPI_TARGETS))])

MAX_TARGET = 50
TARGET_LABEL = ("Monthly target", "الهدف الشهري")
MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"


class TargetRow(BaseClassModel):
    department_id: int
    name: str
    ar_name: str
    color: str
    delivery_points: int
    target: int | None


class MonthlyTargetsResponse(BaseClassModel):
    month: str
    semester_hijri_code: int | None
    departments: list[TargetRow]
    set_by: PersonRef | None = None
    set_at: datetime | None = None


class TargetIn(BaseClassModel):
    department_id: int
    points: int | None = Field(default=None, ge=0, le=MAX_TARGET)


class SetTargetsRequest(BaseClassModel):
    targets: list[TargetIn]


def _parse_month(value: str) -> date:
    year, month = value.split("-")
    first = date(int(year), int(month), 1)
    if first > clock.today().replace(day=1):
        raise HTTPException(status_code=422, detail="A month's target can be set once the month has started")
    return first


def _now() -> datetime:
    return clock.now()


def _given_at(first: date) -> datetime:
    """The month's last minute in Riyadh as stored (naive UTC), or now while the month runs."""
    last_day = first.replace(day=monthrange(first.year, first.month)[1])
    last = datetime.combine(last_day, time(23, 59), CLUB_TIMEZONE).astimezone(UTC).replace(tzinfo=None)
    return min(last, _now())


def _semester(session: Session, first: date) -> Semesters | None:
    return semesters_queries.get_semester_started_by(session, _given_at(first).date())


def _delivery_points(session: Session, first: date) -> dict[int, int]:
    """What each department earned from delivery points on events that started this month."""
    end = first.replace(day=monthrange(first.year, first.month)[1])
    requests = session.scalars(
        select(EventRequests)
        .join(Events, Events.id == EventRequests.event_id)
        .where(EventRequests.stage == EventRequestStage.PUBLISHED)
        .where(func.date(Events.start_datetime).between(first, end))
    ).all()
    grant_ids = [
        (task.kpi or {})["grant_id"]
        for request in requests
        for task in request.tasks
        if (task.kpi or {}).get("grant_id")
    ]
    if not grant_ids:
        return {}
    rows = session.execute(
        select(BonusGrantRecipients.department_id, func.sum(BonusGrants.points))
        .join(BonusGrants, BonusGrants.id == BonusGrantRecipients.bonus_grant_id)
        .where(BonusGrants.id.in_(grant_ids))
        .group_by(BonusGrantRecipients.department_id)
    ).all()
    return {int(dept): int(points or 0) for dept, points in rows if dept is not None}


def _targets(session: Session, row: MonthlyTargets | None) -> dict[int, tuple[BonusGrants, int]]:
    """The month's grants by department."""
    if row is None:
        return {}
    pairs = session.execute(
        select(BonusGrants, BonusGrantRecipients.department_id)
        .join(BonusGrantRecipients, BonusGrantRecipients.bonus_grant_id == BonusGrants.id)
        .where(BonusGrants.bonus_id == row.bonus_id)
    ).all()
    return {int(dept): (grant, grant.points) for grant, dept in pairs if dept is not None}


def _response(session: Session, first: date) -> MonthlyTargetsResponse:
    semester = _semester(session, first)
    row = session.scalar(select(MonthlyTargets).where(MonthlyTargets.month == first))
    targets = _targets(session, row)
    earned = _delivery_points(session, first)
    departments = get_semester_departments(session, semester.id) if semester else []
    return MonthlyTargetsResponse(
        month=first.strftime("%Y-%m"),
        semester_hijri_code=semester.hijri_code if semester else None,
        departments=[
            TargetRow(
                department_id=d.id,
                name=d.name,
                ar_name=d.ar_name,
                color=d.color,
                delivery_points=earned.get(d.id, 0),
                target=targets[d.id][1] if d.id in targets else None,
            )
            for d in departments
        ],
        set_by=person(row.setter) if row else None,
        set_at=row.set_at if row else None,
    )


@router.get("/targets", response_model=MonthlyTargetsResponse)
def get_monthly_targets(session: DB, month: Annotated[str | None, Query(pattern=MONTH_PATTERN)] = None):
    """A month's targets and delivery points per department; this month when none is given."""
    first = _parse_month(month) if month else clock.today().replace(day=1)
    return _response(session, first)


@router.put("/targets/{month}", response_model=MonthlyTargetsResponse)
def set_monthly_targets(
    session: DB, member: CurrentMember, body: SetTargetsRequest, month: Annotated[str, Path(pattern=MONTH_PATTERN)]
):
    """Set the month's targets. A department left out, or sent without points or with 0, gets none."""
    first = _parse_month(month)
    semester = _semester(session, first)
    if semester is None:
        raise HTTPException(status_code=422, detail="No semester had started by then")
    allowed = {d.id for d in get_semester_departments(session, semester.id)}
    wanted = {t.department_id: t.points or 0 for t in body.targets}
    unknown = set(wanted) - allowed
    if unknown:
        raise HTTPException(status_code=422, detail=f"Not on this semester's leaderboard: {sorted(unknown)}")

    row = session.scalar(select(MonthlyTargets).where(MonthlyTargets.month == first).with_for_update())
    if row is None:
        bonus = bonuses_queries.create_bonus(
            session,
            title=f"{TARGET_LABEL[1]} · {first:%Y-%m}",
            semester_id=semester.id,
            given_at=_given_at(first),
            is_public=False,
            created_by=member.id,
        )
        row = MonthlyTargets(month=first, bonus_id=bonus.id, set_by=member.id, set_at=_now())
        session.add(row)
        session.flush()

    current = _targets(session, row)
    for department_id in allowed:
        points = wanted.get(department_id, 0)
        existing = current.get(department_id)
        if points <= 0:
            if existing:
                session.delete(existing[0])
            continue
        if existing:
            existing[0].points = points
            continue
        grant = bonuses_queries.create_bonus_grant(
            session,
            bonus_id=row.bonus_id,
            recipient_type=BonusRecipientType.DEPARTMENT,
            points=points,
            label_en=TARGET_LABEL[0],
            label_ar=TARGET_LABEL[1],
        )
        bonuses_queries.set_grant_recipients(session, grant, [department_id], now=_now())
    row.set_by = member.id
    row.set_at = _now()
    session.commit()
    logger.info("Monthly targets for %s set by member %s", first, member.id)
    refresh_attendance_points_cache()
    return _response(session, first)

"""How the gallery is doing, for the people who run it.

Counted from the rows as they are now, so a deleted project is in none of the
numbers. Every rate comes with the counts it was made from, because at this
size one project can move a percentage a long way.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from statistics import median

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.DB.projects import DEPARTMENT_ID, RIYADH, takes_projects
from app.DB.schema import (
    EventDays,
    Events,
    EventsStatus,
    Forms,
    GalleryVisits,
    ProjectDecision,
    ProjectEventSettings,
    ProjectReviews,
    Projects,
    ProjectStatus,
    ProjectVisits,
    Submissions,
)
from app.services.event_lifecycle import riyadh_now, utc_now

MONTHS = 12
VISIT_DAYS = 30
EVENTS = 30


@dataclass(frozen=True)
class EventRate:
    event_id: int
    event_name: str
    starts_at: datetime
    registered: int
    submitted: int
    published: int


@dataclass(frozen=True)
class MonthCount:
    month: date
    published: int


@dataclass(frozen=True)
class ReviewTime:
    decided: int
    median_hours: float | None
    longest_hours: float | None
    waiting: int
    oldest_waiting_hours: float | None


@dataclass(frozen=True)
class Resubmissions:
    rejected: int  # projects rejected at least once
    resubmitted: int  # of those, sent again
    approved: int  # of those, published in the end


@dataclass(frozen=True)
class ProjectVisitCount:
    project_id: str
    name: str
    visits: int


@dataclass(frozen=True)
class Visits:
    days: int
    gallery: int
    projects: int
    top: list[ProjectVisitCount]


@dataclass(frozen=True)
class Stats:
    events: list[EventRate]
    months: list[MonthCount]
    review_time: ReviewTime
    resubmissions: Resubmissions
    visits: Visits


def _events(session: Session, departments: frozenset[int] | None) -> list[EventRate]:
    """The events that take projects and have started, latest first."""
    starts_at = func.min(EventDays.starts_at)
    registered = (
        select(func.count(func.distinct(Submissions.member_id)))
        .join(Forms, Forms.id == Submissions.form_id)
        .where(Forms.event_id == Events.id, Submissions.is_accepted == 1, Submissions.cancelled_at.is_(None))
        .scalar_subquery()
    )

    def projects(*where):
        return select(func.count(Projects.id)).where(Projects.event_id == Events.id, *where).scalar_subquery()

    query = (
        select(
            Events.id,
            Events.name,
            starts_at,
            registered,
            projects(Projects.status != ProjectStatus.DRAFT),
            projects(Projects.status == ProjectStatus.APPROVED),
        )
        .join(EventDays, EventDays.event_id == Events.id)
        .outerjoin(ProjectEventSettings, ProjectEventSettings.event_id == Events.id)
        .where(Events.status == EventsStatus.PUBLISHED, takes_projects() == 1)
        .group_by(Events.id, Events.name, ProjectEventSettings.accepts_projects)
        .having(starts_at <= riyadh_now())
        .order_by(starts_at.desc())
        .limit(EVENTS)
    )
    if departments is not None:
        query = query.where(Events.department_id.in_(departments))
    return [EventRate(*row) for row in session.execute(query).all()]


def _month(value: datetime) -> date:
    return (value + RIYADH).date().replace(day=1)


def _last_months(today: date) -> list[date]:
    months = [today.replace(day=1)]
    while len(months) < MONTHS:
        months.append((months[-1] - timedelta(days=1)).replace(day=1))
    return months[::-1]


def _hours(start: datetime, end: datetime) -> float:
    return round((end - start).total_seconds() / 3600, 1)


def build(session: Session, departments: frozenset[int] | None) -> Stats:
    """``departments`` narrows everything but the gallery's own visits, which belong to no department."""
    mine = [] if departments is None else [DEPARTMENT_ID.in_(departments)]

    published = session.scalars(
        select(Projects.published_at)
        .outerjoin(Events, Events.id == Projects.event_id)
        .where(Projects.published_at.is_not(None), *mine)
    ).all()
    per_month = [_month(at) for at in published if at is not None]

    rounds = session.execute(
        select(
            ProjectReviews.project_id, ProjectReviews.submitted_at, ProjectReviews.decision, ProjectReviews.decided_at
        )
        .join(Projects, Projects.id == ProjectReviews.project_id)
        .outerjoin(Events, Events.id == Projects.event_id)
        .where(*mine)
        .order_by(ProjectReviews.project_id, ProjectReviews.round)
    ).all()
    decided = [_hours(row.submitted_at, row.decided_at) for row in rounds if row.decided_at is not None]
    waiting = [_hours(row.submitted_at, utc_now()) for row in rounds if row.decision is None]
    outcomes: dict[str, list[ProjectDecision | None]] = {}
    for row in rounds:
        outcomes.setdefault(row.project_id, []).append(row.decision)
    rejected = [d for d in outcomes.values() if ProjectDecision.REJECTED in d]

    since = riyadh_now().date() - timedelta(days=VISIT_DAYS - 1)
    gallery = session.scalar(select(func.sum(GalleryVisits.visits)).where(GalleryVisits.day >= since)) or 0
    total = func.sum(ProjectVisits.visits)
    visited = session.execute(
        select(Projects.id, Projects.name, total)
        .join(ProjectVisits, and_(ProjectVisits.project_id == Projects.id, ProjectVisits.day >= since))
        .outerjoin(Events, Events.id == Projects.event_id)
        .where(*mine)
        .group_by(Projects.id, Projects.name)
        .order_by(total.desc(), Projects.name)
    ).all()

    return Stats(
        events=_events(session, departments),
        months=[MonthCount(m, per_month.count(m)) for m in _last_months(riyadh_now().date())],
        review_time=ReviewTime(
            decided=len(decided),
            median_hours=round(median(decided), 1) if decided else None,
            longest_hours=max(decided, default=None),
            waiting=len(waiting),
            oldest_waiting_hours=max(waiting, default=None),
        ),
        resubmissions=Resubmissions(
            rejected=len(rejected),
            resubmitted=sum(len(d) > d.index(ProjectDecision.REJECTED) + 1 for d in rejected),
            approved=sum(ProjectDecision.APPROVED in d for d in rejected),
        ),
        visits=Visits(
            days=VISIT_DAYS,
            gallery=int(gallery),
            projects=sum(int(row[2]) for row in visited),
            top=[ProjectVisitCount(id_, name, int(visits)) for id_, name, visits in visited[:5]],
        ),
    )

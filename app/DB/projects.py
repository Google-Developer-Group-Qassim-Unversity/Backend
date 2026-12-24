"""Queries for the project gallery. The rules live in app/services/projects.py."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select, text
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.orm import Session, aliased, joinedload, selectinload

from app.DB.schema import (
    Attendances,
    Departments,
    EventDays,
    EventRequests,
    Events,
    EventsStatus,
    Forms,
    GalleryVisits,
    Members,
    ProjectEventSettings,
    ProjectImages,
    ProjectReviews,
    Projects,
    ProjectStatus,
    ProjectTeammates,
    ProjectVisits,
    Submissions,
)

# The kinds of pipeline request whose events take projects unless the department says otherwise.
PROJECT_EVENT_TYPES = ("course", "bootcamp")

# Riyadh has no daylight saving. Timestamps are stored in UTC.
RIYADH = timedelta(hours=3)

# The event's own department while there is an event, else the one copied when the project was made.
DEPARTMENT_ID = func.coalesce(Events.department_id, Projects.department_id)

PUBLIC = and_(Projects.status == ProjectStatus.APPROVED, Projects.hidden_at.is_(None))


@dataclass(frozen=True)
class Page:
    rows: Sequence[Projects]
    total: int


def _query():
    return (
        select(Projects)
        .outerjoin(Events, Events.id == Projects.event_id)
        .options(
            joinedload(Projects.event).joinedload(Events.department),
            joinedload(Projects.department),
            joinedload(Projects.owner),
            selectinload(Projects.teammates),
            selectinload(Projects.images),
            selectinload(Projects.rounds).joinedload(ProjectReviews.decider),
        )
        .execution_options(populate_existing=True)
    )


def get(session: Session, project_id: str, *, lock: bool = False) -> Projects | None:
    if not project_id.isascii():
        return None
    if lock:
        # On its own first: locking the joined query would lock the event and the people too.
        session.scalar(select(Projects.id).where(Projects.id == project_id).with_for_update())
    return session.scalar(_query().where(Projects.id == project_id))


def get_owned(session: Session, member_id: int) -> Sequence[Projects]:
    return session.scalars(_query().where(Projects.owner_id == member_id).order_by(Projects.created_at.desc())).all()


def get_for_event(session: Session, event_id: int, member_id: int) -> Projects | None:
    return session.scalar(_query().where(Projects.event_id == event_id, Projects.owner_id == member_id))


def _matches(search: str) -> ColumnElement[bool]:
    owner, teammate = aliased(Members), aliased(Members)
    return or_(
        Projects.name.contains(search, autoescape=True),
        func.coalesce(Events.name, Projects.event_name).contains(search, autoescape=True),
        exists().where(owner.id == Projects.owner_id, owner.public_name.contains(search, autoescape=True)),
        exists().where(
            ProjectTeammates.project_id == Projects.id,
            teammate.id == ProjectTeammates.member_id,
            teammate.public_name.contains(search, autoescape=True),
        ),
    )


def _page(session: Session, where: list[ColumnElement[bool]], order: tuple, page: int, page_size: int) -> Page:
    total = (
        session.scalar(select(func.count(Projects.id)).outerjoin(Events, Events.id == Projects.event_id).where(*where))
        or 0
    )
    rows = session.scalars(_query().where(*where).order_by(*order).limit(page_size).offset((page - 1) * page_size))
    return Page(rows=rows.all(), total=total)


def list_public(
    session: Session,
    *,
    search: str | None = None,
    event_id: int | None = None,
    department_id: int | None = None,
    year: int | None = None,
    member_id: int | None = None,
    page: int = 1,
    page_size: int = 24,
) -> Page:
    """What anyone may see, featured first and then newest first."""
    where: list[ColumnElement[bool]] = [PUBLIC]
    if search:
        where.append(_matches(search))
    if event_id is not None:
        where.append(Projects.event_id == event_id)
    if department_id is not None:
        where.append(DEPARTMENT_ID == department_id)
    if year is not None:
        where += [
            Projects.published_at >= datetime(year, 1, 1) - RIYADH,
            Projects.published_at < datetime(year + 1, 1, 1) - RIYADH,
        ]
    if member_id is not None:
        where.append(
            or_(
                Projects.owner_id == member_id,
                exists().where(ProjectTeammates.project_id == Projects.id, ProjectTeammates.member_id == member_id),
            )
        )
    order = (Projects.featured_at.is_(None), Projects.published_at.desc(), Projects.id.desc())
    return _page(session, where, order, page, page_size)


def list_for_review(
    session: Session,
    *,
    scope: ColumnElement[bool],
    status: ProjectStatus | None,
    hidden: bool | None,
    event_id: int | None,
    search: str | None,
    page: int,
    page_size: int,
) -> Page:
    """What a reviewer's ``scope`` lets them see. Waiting projects come first, the longest waiting on top."""
    where: list[ColumnElement[bool]] = [scope]
    if status is not None:
        where.append(Projects.status == status)
    if hidden is not None:
        where.append(Projects.hidden_at.is_not(None) if hidden else Projects.hidden_at.is_(None))
    if event_id is not None:
        where.append(Projects.event_id == event_id)
    if search:
        where.append(_matches(search))
    submitted = (
        select(func.max(ProjectReviews.submitted_at))
        .where(ProjectReviews.project_id == Projects.id)
        .correlate(Projects)
        .scalar_subquery()
    )
    waiting = Projects.status == ProjectStatus.PENDING
    order = (waiting.desc(), func.if_(waiting, submitted, None).asc(), submitted.desc(), Projects.id)
    return _page(session, where, order, page, page_size)


def get_filters(session: Session) -> tuple[Sequence, Sequence, Sequence[int]]:
    """The events, departments and years that have something in the gallery."""
    events = session.execute(
        select(Events.id, Events.name, func.count(Projects.id).label("projects"))
        .join(Projects, Projects.event_id == Events.id)
        .where(PUBLIC)
        .group_by(Events.id, Events.name)
        .order_by(func.max(Projects.published_at).desc())
    ).all()
    departments = session.execute(
        select(Departments.id, Departments.name, Departments.ar_name, func.count(Projects.id).label("projects"))
        .select_from(Projects)
        .outerjoin(Events, Events.id == Projects.event_id)
        .join(Departments, Departments.id == DEPARTMENT_ID)
        .where(PUBLIC)
        .group_by(Departments.id, Departments.name, Departments.ar_name)
        .order_by(Departments.ar_name)
    ).all()
    year = func.year(func.timestampadd(text("HOUR"), 3, Projects.published_at))
    years = session.scalars(select(year).where(PUBLIC).group_by(year).order_by(year.desc())).all()
    return events, departments, years


# ---------- which events take projects, and from whom ----------


def _default_takes_projects() -> ColumnElement[bool]:
    return exists().where(EventRequests.event_id == Events.id, EventRequests.event_type.in_(PROJECT_EVENT_TYPES))


def takes_projects() -> ColumnElement[int]:
    """Over a query that outer joins ``ProjectEventSettings``: its answer, else whether it is a course or bootcamp."""
    return func.coalesce(ProjectEventSettings.accepts_projects, _default_takes_projects())


def event_takes_projects(session: Session, event_id: int) -> bool:
    return bool(
        session.scalar(
            select(takes_projects())
            .select_from(Events)
            .outerjoin(ProjectEventSettings, ProjectEventSettings.event_id == Events.id)
            .where(Events.id == event_id)
        )
    )


def set_event_takes_projects(session: Session, event_id: int, accepts: bool, by: int) -> None:
    session.execute(
        insert(ProjectEventSettings)
        .values(event_id=event_id, accepts_projects=int(accepts), changed_by=by)
        .on_duplicate_key_update(accepts_projects=int(accepts), changed_by=by)
    )


def list_events(
    session: Session, department_ids: frozenset[int] | None, search: str | None, limit: int
) -> Sequence[tuple[Events, bool, int]]:
    """Published events, whether each takes projects, and how many were submitted: those that do first."""
    first_day = select(func.min(EventDays.starts_at)).where(EventDays.event_id == Events.id).scalar_subquery()
    submitted = (
        select(func.count(Projects.id))
        .where(Projects.event_id == Events.id, Projects.status != ProjectStatus.DRAFT)
        .scalar_subquery()
    )
    takes = takes_projects()
    query = (
        select(Events, takes, submitted)
        .outerjoin(ProjectEventSettings, ProjectEventSettings.event_id == Events.id)
        .options(joinedload(Events.department))
        .where(Events.status == EventsStatus.PUBLISHED)
        .order_by(takes.desc(), first_day.desc(), Events.id.desc())
        .limit(limit)
    )
    if department_ids is not None:
        query = query.where(Events.department_id.in_(department_ids))
    if search:
        query = query.where(Events.name.contains(search, autoescape=True))
    return [(event, bool(accepts), count) for event, accepts, count in session.execute(query).all()]


def _registered(event_id: Any, member_id: Any) -> ColumnElement[bool]:
    """A member the event accepted, whether or not they checked in, or who attended without registering."""
    return or_(
        exists().where(
            Submissions.member_id == member_id,
            Submissions.form_id == Forms.id,
            Forms.event_id == event_id,
            Submissions.is_accepted == 1,
            Submissions.cancelled_at.is_(None),
        ),
        exists().where(
            Attendances.member_id == member_id,
            Attendances.event_day_id == EventDays.id,
            EventDays.event_id == event_id,
        ),
    )


def get_open_events(session: Session, member_id: int, now: datetime) -> Sequence[Events]:
    """Events the member can start a project for now, the latest first."""
    return session.scalars(
        select(Events)
        .outerjoin(ProjectEventSettings, ProjectEventSettings.event_id == Events.id)
        .where(
            Events.status == EventsStatus.PUBLISHED,
            Events.start_datetime <= now,
            takes_projects() == 1,
            _registered(Events.id, member_id),
            ~exists().where(Projects.event_id == Events.id, Projects.owner_id == member_id),
        )
        .order_by(Events.start_datetime.desc(), Events.id.desc())
    ).all()


def get_registered(session: Session, event_id: int, member_ids: Iterable[int]) -> Sequence[Members]:
    ids = set(member_ids)
    if not ids:
        return []
    return session.scalars(
        select(Members).where(Members.id.in_(ids), Members.deleted_at.is_(None), _registered(event_id, Members.id))
    ).all()


def search_registered(session: Session, event_id: int, search: str, exclude: int, limit: int) -> Sequence[Members]:
    return session.scalars(
        select(Members)
        .where(
            Members.deleted_at.is_(None),
            Members.id != exclude,
            Members.public_name.contains(search, autoescape=True),
            _registered(event_id, Members.id),
        )
        .order_by(Members.public_name, Members.id)
        .limit(limit)
    ).all()


# ---------- images, visits, account deletion ----------


def get_images(session: Session, project_id: str) -> Sequence[ProjectImages]:
    """Saved and not yet saved, in the order they were uploaded."""
    return session.scalars(
        select(ProjectImages).where(ProjectImages.project_id == project_id).order_by(ProjectImages.id)
    ).all()


def count_visit(session: Session, day: date, project_id: str | None) -> None:
    if project_id is None:
        statement = insert(GalleryVisits).values(day=day, visits=1)
        session.execute(statement.on_duplicate_key_update(visits=GalleryVisits.visits + 1))
    else:
        statement = insert(ProjectVisits).values(project_id=project_id, day=day, visits=1)
        session.execute(statement.on_duplicate_key_update(visits=ProjectVisits.visits + 1))


def _unpublished_of(member_id: int) -> ColumnElement[bool]:
    return and_(Projects.owner_id == member_id, Projects.status != ProjectStatus.APPROVED)


def get_unpublished_images(session: Session, member_id: int) -> Sequence[ProjectImages]:
    return session.scalars(
        select(ProjectImages).join(Projects, Projects.id == ProjectImages.project_id).where(_unpublished_of(member_id))
    ).all()


def forget_member(session: Session, member_id: int) -> None:
    """For a deleted account: what only they could see goes, and what was published stays without their name."""
    session.execute(delete(Projects).where(_unpublished_of(member_id)))
    session.execute(delete(ProjectTeammates).where(ProjectTeammates.member_id == member_id))

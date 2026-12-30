"""The project gallery's rules: who may submit, what a save changes, and what a decision does.

A project goes draft -> pending -> approved or rejected, and a rejected one goes
back to pending when its owner sends it again. Each trip through review is a
``ProjectReviews`` row. A published project stays public when its owner edits
it; the department is told, and can hide it.

Functions here change the session and leave the commit, the emails and the
Website's cache to the router.
"""

from collections.abc import Iterable
from typing import Any, Literal

from sqlalchemy import ColumnElement, and_, or_, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.DB import projects as queries
from app.DB.schema import (
    Departments,
    Events,
    EventsStatus,
    Members,
    ProjectDecision,
    ProjectImages,
    ProjectReviews,
    Projects,
    ProjectStatus,
    ProjectTeammates,
    ProjectType,
)
from app.exceptions import NotFound, ProjectRefused
from app.services import project_content, project_github, project_images
from app.services.event_lifecycle import riyadh_now, utc_now
from app.services.permissions.access import Access
from app.services.permissions.catalogue import Perm

MAX_IMAGES = 3
# Uploads the owner hasn't saved yet count too, up to this many in all.
MAX_STORED_IMAGES = 9

# Only these are made of code, so only these can come from a repository.
GITHUB_TYPES = frozenset({ProjectType.SOFTWARE, ProjectType.AI, ProjectType.HARDWARE})

Eligibility = Literal["sign_in", "closed", "not_started", "not_registered", "open", "has_project"]


# ---------- reading ----------


def department_of(project: Projects) -> Departments | None:
    if project.event is not None and project.event.department is not None:
        return project.event.department
    return project.department


def event_name(project: Projects) -> str:
    return project.event.name if project.event is not None else project.event_name


def is_public(project: Projects) -> bool:
    return project.status == ProjectStatus.APPROVED and project.hidden_at is None


def last_round(project: Projects) -> ProjectReviews | None:
    return project.rounds[-1] if project.rounds else None


def _department_ids(project: Projects) -> frozenset[int]:
    department = department_of(project)
    return frozenset({department.id}) if department else frozenset()


def can_review(access: Access, project: Projects) -> bool:
    return access.can(Perm.PROJECTS_REVIEW_ALL) or access.can_any(Perm.PROJECTS_REVIEW, _department_ids(project))


def can_hide(access: Access, project: Projects) -> bool:
    return access.can_any(Perm.PROJECTS_HIDE, _department_ids(project))


def _scopes(access: Access) -> tuple[frozenset[int] | None, frozenset[int] | None]:
    """The departments whose submitted, and whose published, projects the caller works with. None is all of them."""
    review = None if access.can(Perm.PROJECTS_REVIEW_ALL) else access.departments_for(Perm.PROJECTS_REVIEW)
    hide = access.departments_for(Perm.PROJECTS_HIDE)
    everywhere = access.can(Perm.PROJECTS_FEATURE) or access.can(Perm.PROJECTS_DELETE)
    published = None if everywhere or review is None or hide is None else review | hide
    return review, published


def review_scope(access: Access) -> ColumnElement[bool]:
    """What the caller sees in Admin. A draft is its owner's alone, and undecided work is for reviewers."""

    def within(departments: frozenset[int] | None) -> ColumnElement[bool]:
        return true() if departments is None else queries.DEPARTMENT_ID.in_(departments)

    review, published = _scopes(access)
    return or_(
        and_(Projects.status.in_((ProjectStatus.PENDING, ProjectStatus.REJECTED)), within(review)),
        and_(Projects.status == ProjectStatus.APPROVED, within(published)),
    )


def can_see_in_admin(access: Access, project: Projects) -> bool:
    if project.status == ProjectStatus.DRAFT:
        return False
    review, published = _scopes(access)
    departments = published if project.status == ProjectStatus.APPROVED else review
    return departments is None or bool(departments & _department_ids(project))


def can_view(project: Projects, member: Members | None, access: Access) -> bool:
    if is_public(project):
        return True
    if member is not None and member.id == project.owner_id:
        return True
    return can_see_in_admin(access, project)


def find(session: Session, project_id: str, *, lock: bool = False) -> Projects:
    project = queries.get(session, project_id, lock=lock)
    if project is None:
        raise NotFound("Project", project_id)
    return project


def find_owned(session: Session, project_id: str, member: Members, *, lock: bool = False) -> Projects:
    """Someone else's project answers as if it did not exist, so ids tell nothing."""
    project = find(session, project_id, lock=lock)
    if project.owner_id != member.id:
        raise NotFound("Project", project_id)
    return project


def find_for_admin(session: Session, project_id: str, access: Access, *, lock: bool = False) -> Projects:
    project = find(session, project_id, lock=lock)
    if not can_see_in_admin(access, project):
        raise NotFound("Project", project_id)
    return project


# ---------- who may submit ----------


def eligibility(session: Session, event: Events, member: Members | None) -> tuple[Eligibility, Projects | None]:
    """Whether the member may start a project for the event, or the one they already have."""
    if member is not None:
        own = queries.get_for_event(session, event.id, member.id)
        if own is not None:
            return "has_project", own
    if event.status != EventsStatus.PUBLISHED or not queries.event_takes_projects(session, event.id):
        return "closed", None
    if event.start_datetime > riyadh_now():
        return "not_started", None
    if member is None:
        return "sign_in", None
    if not queries.get_registered(session, event.id, [member.id]):
        return "not_registered", None
    return "open", None


_REFUSALS: dict[str, tuple[str, int]] = {
    "has_project": ("You already have a project for this event", 409),
    "closed": ("This event does not take projects", 409),
    "not_started": ("Projects open when the event starts", 409),
    "not_registered": ("Only members registered for this event can submit a project", 403),
}


def _refuse(state: str) -> ProjectRefused:
    detail, status = _REFUSALS[state]
    return ProjectRefused(f"project_{state}", detail, status)


# ---------- the owner ----------


def create(session: Session, event: Events, member: Members, name: str, type_: ProjectType) -> Projects:
    state, _ = eligibility(session, event, member)
    if state != "open":
        raise _refuse(state)
    project = Projects(
        event_id=event.id,
        event_name=event.name,
        department_id=event.department_id,
        owner_id=member.id,
        name=name,
        type=type_,
        content="",
        references=[],
    )
    session.add(project)
    try:
        session.flush()
    except IntegrityError as error:
        # Two clicks at once: the unique index let one of them through.
        session.rollback()
        raise _refuse("has_project") from error
    return project


def _set_teammates(session: Session, project: Projects, member_ids: Iterable[int]) -> bool:
    wanted = set(member_ids) - {project.owner_id}
    current = {member.id for member in project.teammates}
    if added := wanted - current:
        registered = (
            {m.id for m in queries.get_registered(session, project.event_id, added)} if project.event_id else set()
        )
        if added - registered:
            raise ProjectRefused("teammate_not_registered", "Teammates must be registered for the same event", 422)
    for link in session.query(ProjectTeammates).filter(
        ProjectTeammates.project_id == project.id, ProjectTeammates.member_id.in_(current - wanted)
    ):
        session.delete(link)
    session.add_all(ProjectTeammates(project_id=project.id, member_id=member_id) for member_id in added)
    return wanted != current


def _set_images(session: Session, project: Projects, image_ids: list[str]) -> tuple[bool, list[ProjectImages]]:
    """Attach these images, in this order. Every other one of the project's is dropped, and returned."""
    stored = {image.id: image for image in queries.get_images(session, project.id)}
    if len(set(image_ids)) != len(image_ids) or len(image_ids) > MAX_IMAGES:
        raise ProjectRefused("too_many_images", f"A project can have up to {MAX_IMAGES} images", 422)
    if set(image_ids) - set(stored):
        raise ProjectRefused("image_not_found", "One of the images is not on this project", 422)
    placed = {image.position: image.id for image in stored.values() if image.position is not None}
    before = [placed[position] for position in sorted(placed)]
    for position, image_id in enumerate(image_ids):
        stored[image_id].position = position
    return before != image_ids, [image for image_id, image in stored.items() if image_id not in image_ids]


def _require_complete(project: Projects) -> None:
    if not project.excerpt and not project.content.strip():
        raise ProjectRefused("project_incomplete", "Write about the project before sending it", 422)


def save(session: Session, project: Projects, changes: dict[str, Any]) -> tuple[bool, list[str]]:
    """Apply the owner's changes. Returns whether anything changed, and the stored files to delete after the commit.

    ``changes`` has only the fields the request sent: name, type, content,
    github_url, references, teammate_ids, image_ids.
    """
    changed = False
    if "github_url" in changes and changes["github_url"] and changes["github_url"] != project.github_url:
        changes["github_url"] = project_github.check(changes["github_url"])
    for field in ("name", "type", "content", "github_url", "references"):
        if field in changes and getattr(project, field) != changes[field]:
            setattr(project, field, changes[field])
            changed = True
    if project.github_url and project.type not in GITHUB_TYPES:
        project.github_url, changed = None, True
    if "content" in changes:
        project.excerpt = project_content.to_excerpt(project.content)
    if "teammate_ids" in changes:
        changed |= _set_teammates(session, project, changes["teammate_ids"])
    dropped: list[str] = []
    if "image_ids" in changes:
        images_changed, removed = _set_images(session, project, changes["image_ids"])
        dropped = [project_images.key(image) for image in removed]
        for image in removed:
            session.delete(image)
        changed |= images_changed
    if project.status in (ProjectStatus.PENDING, ProjectStatus.APPROVED):
        _require_complete(project)
    if changed:
        project.version += 1
        if project.status == ProjectStatus.APPROVED:
            project.edited_at = utc_now()
    session.flush()
    return changed, dropped


def submit(session: Session, project: Projects, member: Members) -> None:
    """Send it to review, the first time or again after a rejection."""
    if project.status not in (ProjectStatus.DRAFT, ProjectStatus.REJECTED):
        raise ProjectRefused("project_not_editable", "This project was already submitted")
    if not project.rounds:
        # Once it has been through review it keeps its place, even if the event stops taking new ones.
        if project.event is None:
            raise _refuse("closed")
        if not queries.event_takes_projects(session, project.event.id):
            raise _refuse("closed")
        if not queries.get_registered(session, project.event.id, [member.id]):
            raise _refuse("not_registered")
    _require_complete(project)
    project.status = ProjectStatus.PENDING
    session.add(ProjectReviews(project_id=project.id, round=len(project.rounds) + 1, submitted_at=utc_now()))
    session.flush()


# ---------- the reviewers ----------


def decide(
    session: Session, project: Projects, reviewer: Members, access: Access, version: int, reason: str | None
) -> ProjectDecision:
    """Approve, or reject when there is a ``reason``."""
    if not can_review(access, project):
        access.require_any(Perm.PROJECTS_REVIEW, _department_ids(project))
    team = {project.owner_id, *(member.id for member in project.teammates)}
    if reviewer.id in team and not access.is_super_admin:
        raise ProjectRefused("own_project", "Someone else has to review a project you made", 403)
    if project.status != ProjectStatus.PENDING:
        raise ProjectRefused("project_not_pending", "This project was already decided")
    if project.version != version:
        raise ProjectRefused("project_changed", "The owner changed the project while you were reading it")
    review = last_round(project)
    assert review is not None, "a pending project has a review round"
    decision = ProjectDecision.REJECTED if reason else ProjectDecision.APPROVED
    review.decision, review.reason = decision, reason
    review.decided_by, review.decided_at = reviewer.id, utc_now()
    if decision == ProjectDecision.APPROVED:
        project.status, project.published_at = ProjectStatus.APPROVED, review.decided_at
    else:
        project.status = ProjectStatus.REJECTED
    session.flush()
    return decision


def set_hidden(session: Session, project: Projects, hidden: bool, by: Members, access: Access) -> None:
    access.require_any(Perm.PROJECTS_HIDE, _department_ids(project))
    if project.status != ProjectStatus.APPROVED:
        raise ProjectRefused("project_not_published", "Only a published project can be hidden")
    if hidden and project.hidden_at is None:
        project.hidden_at, project.hidden_by = utc_now(), by.id
        project.featured_at = project.featured_by = None
    elif not hidden:
        project.hidden_at = project.hidden_by = None
    session.flush()


def set_featured(session: Session, project: Projects, featured: bool, by: Members) -> None:
    if featured and not is_public(project):
        raise ProjectRefused("project_not_published", "Only a project in the gallery can be featured")
    if featured and project.featured_at is None:
        project.featured_at, project.featured_by = utc_now(), by.id
    elif not featured:
        project.featured_at = project.featured_by = None
    session.flush()

"""The project gallery (GDG-60, GDG-69): what members made in courses and bootcamps.

``/projects`` is the public gallery and the owner's own project. ``/projects/admin``
is the review queue, the numbers, and which events take projects. The rules are in
``app/services/projects.py``.

While the gallery's switch is off (``app/routers/project_gallery.py``), every route here is a 404.
"""

import math
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, File, Query, UploadFile

from app.clients import R2Client
from app.DB import events as event_queries
from app.DB import projects as queries
from app.DB.schema import ProjectImages, ProjectStatus
from app.dependencies import DB
from app.exceptions import NotFound
from app.helpers import CurrentMember, MemberOrGuest
from app.leaderboard_cache import refresh_projects_cache
from app.routers import project_models as models
from app.routers.models import PaginationMeta_model
from app.routers.responses import MessageResponse
from app.services import project_emails, project_github, project_images, project_stats
from app.services import projects as rules
from app.services.event_lifecycle import riyadh_now
from app.services.permissions.catalogue import Perm
from app.services.permissions.dependencies import CurrentAccess
from app.services.permissions.departments import event_departments
from app.services.permissions.guards import Require, RequireAny
from app.services.pipeline_notifications import send_after_commit
from app.services.project_gallery import require_gallery_on

router = APIRouter(prefix="/projects", tags=["Projects"], dependencies=[Depends(require_gallery_on)])

GALLERY_ADMINS = RequireAny(
    Perm.PROJECTS_REVIEW,
    Perm.PROJECTS_REVIEW_ALL,
    Perm.PROJECTS_HIDE,
    Perm.PROJECTS_INTAKE,
    Perm.PROJECTS_FEATURE,
    Perm.PROJECTS_DELETE,
)

Search = Annotated[str | None, Query(max_length=100)]
PageNumber = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=60)]


def _meta(total: int, page: int, page_size: int) -> PaginationMeta_model:
    return PaginationMeta_model(
        total=total, page=page, page_size=page_size, total_pages=max(1, math.ceil(total / page_size))
    )


# ---------- the gallery ----------


@router.get("", response_model=models.ProjectListResponse)
def list_projects(
    session: DB,
    search: Search = None,
    event_id: int | None = None,
    department_id: int | None = None,
    year: Annotated[int | None, Query(ge=2000, le=2100)] = None,
    member_id: int | None = None,
    page: PageNumber = 1,
    page_size: PageSize = 24,
):
    """Published projects, featured first and then newest first. ``member_id`` is owner or teammate."""
    found = queries.list_public(
        session,
        search=(search or "").strip() or None,
        event_id=event_id,
        department_id=department_id,
        year=year,
        member_id=member_id,
        page=page,
        page_size=page_size,
    )
    return models.ProjectListResponse(
        items=[models.card(project) for project in found.rows], meta=_meta(found.total, page, page_size)
    )


@router.get("/filters", response_model=models.ProjectFilters)
def get_filters(session: DB):
    """The courses, departments and years that have something in the gallery."""
    events, departments, years = queries.get_filters(session)
    return models.ProjectFilters(
        events=[models.ProjectFilterOption.model_validate(row) for row in events],
        departments=[models.ProjectFilterOption.model_validate(row) for row in departments],
        years=list(years),
    )


@router.post("/visits", response_model=MessageResponse)
def count_visit(body: models.ProjectVisitRequest, session: DB):
    """Count one opening of the gallery, or of a published project's page. Nothing about the visitor is kept."""
    if body.project_id is not None and not rules.is_public(rules.find(session, body.project_id)):
        raise NotFound("Project", body.project_id)
    queries.count_visit(session, riyadh_now().date(), body.project_id)
    session.commit()
    return {"message": "Counted"}


# ---------- the owner ----------


@router.get("/mine", response_model=list[models.OwnProject])
def list_own_projects(session: DB, member: CurrentMember):
    """The caller's projects in any state, newest first."""
    return [models.own(project) for project in queries.get_owned(session, member.id)]


@router.get("/mine/{project_id}", response_model=models.OwnProject)
def get_own_project(project_id: str, session: DB, member: CurrentMember):
    return models.own(rules.find_owned(session, project_id, member))


@router.get("/events", response_model=list[models.ProjectEvent])
def list_open_events(session: DB, member: CurrentMember):
    """The courses and bootcamps the caller can add a project for now, the latest first."""
    return [models.event(row) for row in queries.get_open_events(session, member.id, riyadh_now())]


@router.get("/events/{event_id:int}/eligibility", response_model=models.ProjectEligibility)
def get_eligibility(event_id: int, session: DB, member: MemberOrGuest):
    """Whether the caller can add a project for this event, or the one they already have."""
    state, project = rules.eligibility(session, event_queries.get_event_by_id(session, event_id), member)
    return models.ProjectEligibility(
        state=state, project_id=project.id if project else None, project_status=project.status if project else None
    )


@router.get("/events/{event_id:int}/teammates", response_model=list[models.ProjectPerson])
def search_teammates(
    event_id: int, session: DB, member: CurrentMember, q: Annotated[str, Query(min_length=2, max_length=60)]
):
    """People registered for the same event, by their public name. Only for someone registered for it too."""
    if not queries.get_registered(session, event_id, [member.id]):
        return []
    return [models.person(row) for row in queries.search_registered(session, event_id, q.strip(), member.id, 8)]


@router.post("/github", response_model=models.GitHubImport)
def import_from_github(body: models.GitHubImportRequest, _member: CurrentMember):
    """A public repository's name and README, for the owner to edit. Nothing is saved."""
    return models.GitHubImport.model_validate(project_github.read(body.url))


@router.post("", response_model=models.OwnProject, status_code=201)
def create_project(body: models.CreateProjectRequest, session: DB, member: CurrentMember):
    """Start a private draft."""
    event = event_queries.get_event_by_id(session, body.event_id)
    project = rules.create(session, event, member, body.name, body.type)
    session.commit()
    return models.own(rules.find(session, project.id))


@router.patch("/{project_id}", response_model=models.OwnProject)
def save_project(
    project_id: str,
    body: models.SaveProjectRequest,
    session: DB,
    member: CurrentMember,
    r2: R2Client,
    background_tasks: BackgroundTasks,
):
    """Save the owner's changes. A published project changes at once, and its department is told."""
    project = rules.find_owned(session, project_id, member, lock=True)
    changed, dropped = rules.save(session, project, body.model_dump(exclude_unset=True))
    session.commit()
    project = rules.find(session, project_id)
    if dropped:
        background_tasks.add_task(project_images.delete, r2, dropped)
    if changed and project.status == ProjectStatus.APPROVED:
        send_after_commit(session, background_tasks, [project_emails.edited(session, project)])
        refresh_projects_cache()
        project = rules.find(session, project_id)
    return models.own(project)


@router.post("/{project_id}/submit", response_model=models.OwnProject)
def submit_project(project_id: str, session: DB, member: CurrentMember):
    """Send a draft, or a rejected project, to review."""
    project = rules.find_owned(session, project_id, member, lock=True)
    rules.submit(session, project, member)
    session.commit()
    return models.own(rules.find(session, project_id))


@router.post("/{project_id}/images", response_model=models.ProjectImage, status_code=201)
def upload_image(
    project_id: str,
    session: DB,
    member: CurrentMember,
    r2: R2Client,
    background_tasks: BackgroundTasks,
    file: Annotated[UploadFile, File()],
):
    """Store a picture. It is on the project only once ``image_ids`` names it."""
    rules.find_owned(session, project_id, member)
    body, width, height = project_images.to_webp(file.file.read(project_images.MAX_BYTES + 1))
    rules.find_owned(session, project_id, member, lock=True)
    stored = queries.get_images(session, project_id)
    dropped = [row for row in stored if row.position is None][: max(0, len(stored) + 1 - rules.MAX_STORED_IMAGES)]
    dropped_keys = [project_images.key(row) for row in dropped]
    for row in dropped:
        session.delete(row)
    image = ProjectImages(project_id=project_id, width=width, height=height)
    session.add(image)
    session.flush()
    project_images.store(r2, image, body)
    result = models.image(image)
    session.commit()
    if dropped_keys:
        background_tasks.add_task(project_images.delete, r2, dropped_keys)
    return result


@router.delete("/{project_id}/teammates/me", response_model=MessageResponse)
def leave_project(project_id: str, session: DB, member: CurrentMember):
    """Take the caller's name off a project someone else added them to."""
    project = rules.find(session, project_id, lock=True)
    if member.id not in {row.id for row in project.teammates}:
        raise NotFound("Project", project_id)
    project.teammates = [row for row in project.teammates if row.id != member.id]
    session.commit()
    refresh_projects_cache()
    return {"message": "You are no longer on this project"}


@router.delete("/{project_id}", response_model=MessageResponse)
def delete_own_project(
    project_id: str, session: DB, member: CurrentMember, r2: R2Client, background_tasks: BackgroundTasks
):
    rules.find_owned(session, project_id, member, lock=True)
    return _delete(session, project_id, r2, background_tasks)


def _delete(session, project_id: str, r2, background_tasks: BackgroundTasks) -> dict:
    project = rules.find(session, project_id)
    was_public = rules.is_public(project)
    keys = [project_images.key(row) for row in queries.get_images(session, project_id)]
    session.delete(project)
    session.commit()
    if keys:
        background_tasks.add_task(project_images.delete, r2, keys)
    if was_public:
        refresh_projects_cache()
    return {"message": "The project was deleted"}


# ---------- Admin ----------


@router.get("/admin", response_model=models.AdminProjectList, dependencies=[Depends(GALLERY_ADMINS)])
def list_for_review(
    session: DB,
    access: CurrentAccess,
    status: ProjectStatus | None = None,
    hidden: bool | None = None,
    event_id: int | None = None,
    search: Search = None,
    page: PageNumber = 1,
    page_size: PageSize = 20,
):
    """The projects the caller reviews or looks after, the longest waiting first."""
    found = queries.list_for_review(
        session,
        scope=rules.review_scope(access),
        status=status,
        hidden=hidden,
        event_id=event_id,
        search=(search or "").strip() or None,
        page=page,
        page_size=page_size,
    )
    return models.AdminProjectList(
        items=[models.admin_row(project) for project in found.rows], meta=_meta(found.total, page, page_size)
    )


@router.get("/admin/stats", response_model=models.ProjectStats, dependencies=[Depends(GALLERY_ADMINS)])
def get_stats(session: DB, access: CurrentAccess):
    """How the gallery is doing, for the departments whose projects the caller reviews."""
    departments = None if access.can(Perm.PROJECTS_REVIEW_ALL) else access.departments_for(Perm.PROJECTS_REVIEW)
    return models.ProjectStats.model_validate(project_stats.build(session, departments))


@router.get("/admin/events", response_model=list[models.ProjectEventRow], dependencies=[Depends(GALLERY_ADMINS)])
def list_project_events(session: DB, access: CurrentAccess, search: Search = None):
    """Published events and whether each takes projects, the ones that do first."""
    review = None if access.can(Perm.PROJECTS_REVIEW_ALL) else access.departments_for(Perm.PROJECTS_REVIEW)
    intake = access.departments_for(Perm.PROJECTS_INTAKE)
    departments = None if review is None or intake is None else review | intake
    rows = queries.list_events(session, departments, (search or "").strip() or None, limit=60)
    return [
        models.ProjectEventRow(
            id=event.id,
            name=event.name,
            start_datetime=event.start_datetime,
            department=models.ProjectDepartment.model_validate(event.department) if event.department else None,
            accepts_projects=accepts,
            projects=count,
            can_change=access.can_any(
                Perm.PROJECTS_INTAKE, frozenset({event.department_id} if event.department_id else ())
            ),
        )
        for event, accepts, count in rows
    ]


@router.put(
    "/admin/events/{event_id:int}",
    response_model=MessageResponse,
    dependencies=[Depends(Require(Perm.PROJECTS_INTAKE, event_departments))],
)
def set_event_intake(event_id: int, body: models.ProjectIntakeRequest, session: DB, member: CurrentMember):
    """Open or close an event to new projects. The ones it already has are not touched."""
    queries.set_event_takes_projects(session, event_id, body.accepts_projects, member.id)
    session.commit()
    return {"message": "Saved"}


@router.get("/admin/{project_id}", response_model=models.AdminProject, dependencies=[Depends(GALLERY_ADMINS)])
def get_for_review(project_id: str, session: DB, access: CurrentAccess):
    return models.admin(rules.find_for_admin(session, project_id, access), access)


def _decide(session, project_id, member, access, version, reason, background_tasks) -> models.AdminProject:
    project = rules.find_for_admin(session, project_id, access, lock=True)
    rules.decide(session, project, member, access, version, reason)
    session.commit()
    project = rules.find(session, project_id)
    send_after_commit(session, background_tasks, [project_emails.decision(project, member)])
    if project.status == ProjectStatus.APPROVED:
        refresh_projects_cache()
    return models.admin(rules.find(session, project_id), access)


@router.post("/admin/{project_id}/approve", response_model=models.AdminProject, dependencies=[Depends(GALLERY_ADMINS)])
def approve_project(
    project_id: str,
    body: models.ApproveProjectRequest,
    session: DB,
    member: CurrentMember,
    access: CurrentAccess,
    background_tasks: BackgroundTasks,
):
    """Publish it. ``version`` is the one the reviewer read: 409 ``project_changed`` when the owner saved since."""
    return _decide(session, project_id, member, access, body.version, None, background_tasks)


@router.post("/admin/{project_id}/reject", response_model=models.AdminProject, dependencies=[Depends(GALLERY_ADMINS)])
def reject_project(
    project_id: str,
    body: models.RejectProjectRequest,
    session: DB,
    member: CurrentMember,
    access: CurrentAccess,
    background_tasks: BackgroundTasks,
):
    """Send it back to its owner with the reason."""
    return _decide(session, project_id, member, access, body.version, body.reason, background_tasks)


@router.put("/admin/{project_id}/hidden", response_model=models.AdminProject, dependencies=[Depends(GALLERY_ADMINS)])
def hide_project(
    project_id: str, body: models.HideProjectRequest, session: DB, member: CurrentMember, access: CurrentAccess
):
    """Take a published project out of every public page, or put it back. Hiding also stops featuring it."""
    project = rules.find_for_admin(session, project_id, access, lock=True)
    rules.set_hidden(session, project, body.hidden, member, access)
    session.commit()
    refresh_projects_cache()
    return models.admin(rules.find(session, project_id), access)


@router.put(
    "/admin/{project_id}/featured",
    response_model=models.AdminProject,
    dependencies=[Depends(Require(Perm.PROJECTS_FEATURE))],
)
def feature_project(
    project_id: str, body: models.FeatureProjectRequest, session: DB, member: CurrentMember, access: CurrentAccess
):
    """Show a published project at the top of the gallery, or stop."""
    project = rules.find_for_admin(session, project_id, access, lock=True)
    rules.set_featured(session, project, body.featured, member)
    session.commit()
    refresh_projects_cache()
    return models.admin(rules.find(session, project_id), access)


@router.delete(
    "/admin/{project_id}", response_model=MessageResponse, dependencies=[Depends(Require(Perm.PROJECTS_DELETE))]
)
def delete_project(
    project_id: str, session: DB, access: CurrentAccess, r2: R2Client, background_tasks: BackgroundTasks
):
    """Delete a project and its pictures for good."""
    rules.find_for_admin(session, project_id, access, lock=True)
    return _delete(session, project_id, r2, background_tasks)


# Last: it matches any one segment.
@router.get("/{project_id}", response_model=models.ProjectDetail)
def get_project(project_id: str, session: DB, member: MemberOrGuest, access: CurrentAccess):
    """A published project, for anyone. One that isn't is a 404 except to its owner and its reviewers."""
    project = rules.find(session, project_id)
    if not rules.can_view(project, member, access):
        raise NotFound("Project", project_id)
    return models.detail(project)

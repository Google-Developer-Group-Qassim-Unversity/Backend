"""What the project gallery's routes take and return."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, AnyHttpUrl, Field, TypeAdapter, model_validator

from app.DB.schema import (
    Events,
    EventsStatus,
    Members,
    ProjectDecision,
    ProjectImages,
    Projects,
    ProjectStatus,
    ProjectType,
)
from app.member_names import validate_member_name
from app.routers.club_structure_models import UtcDateTime
from app.routers.models import BaseClassModel, PaginationMeta_model
from app.services import project_content, project_images
from app.services import projects as rules
from app.services.permissions.access import Access
from app.services.permissions.catalogue import Perm

MAX_TEAMMATES = 10
MAX_REFERENCES = 8

_http_url = TypeAdapter(AnyHttpUrl)


def _web_address(value: str) -> str:
    """An http(s) address without a username in it, which can make a link read as another site."""
    parsed = _http_url.validate_python(value.strip())
    if parsed.username or parsed.password:
        raise ValueError("The link can't have a username in it")
    return str(parsed)


ProjectName = Annotated[str, AfterValidator(lambda value: validate_member_name(value, max_length=120))]
WebAddress = Annotated[str, Field(max_length=500), AfterValidator(_web_address)]


# ---------- what the owner sends ----------


class ProjectReference(BaseClassModel):
    label: Annotated[str, AfterValidator(lambda value: validate_member_name(value, max_length=120))]
    url: WebAddress


class CreateProjectRequest(BaseClassModel):
    event_id: int
    name: ProjectName
    type: ProjectType


class SaveProjectRequest(BaseClassModel):
    """Only the fields that are sent change. ``image_ids`` is every image to keep, in order, the cover first."""

    name: ProjectName | None = None
    type: ProjectType | None = None
    content: str | None = Field(default=None, max_length=project_content.MAX_CONTENT)
    github_url: str | None = Field(default=None, max_length=200)
    references: list[ProjectReference] | None = Field(default=None, max_length=MAX_REFERENCES)
    teammate_ids: list[int] | None = Field(default=None, max_length=MAX_TEAMMATES)
    image_ids: list[str] | None = Field(default=None, max_length=rules.MAX_IMAGES)

    @model_validator(mode="after")
    def _only_github_can_be_cleared(self) -> "SaveProjectRequest":
        for field in self.model_fields_set - {"github_url"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} can't be null")
        return self


class GitHubImportRequest(BaseClassModel):
    url: str = Field(max_length=200)


class ProjectVisitRequest(BaseClassModel):
    """``project_id`` is null for the gallery itself."""

    project_id: str | None = Field(default=None, max_length=36)


# ---------- what the reviewers send ----------


class ApproveProjectRequest(BaseClassModel):
    version: int


class RejectProjectRequest(BaseClassModel):
    version: int
    reason: Annotated[str, Field(max_length=2000), AfterValidator(str.strip), Field(min_length=3)]


class HideProjectRequest(BaseClassModel):
    hidden: bool


class FeatureProjectRequest(BaseClassModel):
    featured: bool


class ProjectIntakeRequest(BaseClassModel):
    accepts_projects: bool


# ---------- what everyone sees ----------


class ProjectPerson(BaseClassModel):
    """``id`` is null once the account was deleted: there is no profile to open."""

    id: int | None
    name: str


class ProjectEvent(BaseClassModel):
    """``id`` is null when the event was deleted or is not public, and only its name is left."""

    id: int | None
    name: str
    image_url: str | None = None
    start_date: date | None = None


class ProjectDepartment(BaseClassModel):
    id: int
    name: str
    ar_name: str


class ProjectImage(BaseClassModel):
    id: str
    url: str
    width: int
    height: int


class ProjectCard(BaseClassModel):
    id: str
    name: str
    type: ProjectType
    excerpt: str
    cover: ProjectImage | None
    event: ProjectEvent
    department: ProjectDepartment | None
    owner: ProjectPerson
    teammates: list[ProjectPerson]
    is_featured: bool
    published_at: UtcDateTime | None


class ProjectListResponse(BaseClassModel):
    items: list[ProjectCard]
    meta: PaginationMeta_model


class ProjectDetail(ProjectCard):
    """``content_html`` is already safe to put on the page. ``status`` is only ever not approved for its owner and
    reviewers, who are the only ones to get such a project at all."""

    content_html: str
    images: list[ProjectImage]
    references: list[ProjectReference]
    github_url: str | None
    edited_at: UtcDateTime | None
    status: ProjectStatus
    is_hidden: bool


class ProjectFilterOption(BaseClassModel):
    id: int
    name: str
    ar_name: str | None = None
    projects: int


class ProjectFilters(BaseClassModel):
    events: list[ProjectFilterOption]
    departments: list[ProjectFilterOption]
    years: list[int]


# ---------- what the owner sees ----------


class OwnProject(ProjectDetail):
    """Everything about the owner's project, with the Markdown as they wrote it."""

    content: str
    submitted_at: UtcDateTime | None
    # Why it was rejected, while it is.
    rejection_reason: str | None
    created_at: UtcDateTime
    updated_at: UtcDateTime


class ProjectEligibility(BaseClassModel):
    """Whether the caller can add a project for the event.

    ``closed``: the event takes none. ``sign_in``: nobody is signed in.
    ``has_project``: they have one, and ``project_id`` is it.
    """

    state: Literal["sign_in", "closed", "not_started", "not_registered", "open", "has_project"]
    project_id: str | None = None
    project_status: ProjectStatus | None = None


class GitHubImport(BaseClassModel):
    url: str
    name: str
    description: str
    readme: str


# ---------- what the reviewers see ----------


class AdminProjectRow(ProjectCard):
    status: ProjectStatus
    is_hidden: bool
    submitted_at: UtcDateTime | None
    round: int
    edited_at: UtcDateTime | None


class AdminProjectList(BaseClassModel):
    items: list[AdminProjectRow]
    meta: PaginationMeta_model


class ProjectReviewRound(BaseClassModel):
    round: int
    submitted_at: UtcDateTime
    decision: ProjectDecision | None
    reason: str | None
    decided_by: str | None
    decided_at: UtcDateTime | None


class ProjectActions(BaseClassModel):
    """What the caller may do to this project now."""

    review: bool
    hide: bool
    feature: bool
    delete: bool


class AdminProject(ProjectDetail):
    version: int
    owner_full_name: str
    reviews: list[ProjectReviewRound]
    can: ProjectActions


class ProjectEventRow(BaseClassModel):
    id: int
    name: str
    start_datetime: datetime
    department: ProjectDepartment | None
    accepts_projects: bool
    projects: int
    can_change: bool


class EventRateStat(BaseClassModel):
    event_id: int
    event_name: str
    starts_at: datetime
    registered: int
    submitted: int
    published: int


class MonthStat(BaseClassModel):
    month: date
    published: int


class ReviewTimeStat(BaseClassModel):
    decided: int
    median_hours: float | None
    longest_hours: float | None
    waiting: int
    oldest_waiting_hours: float | None


class ResubmissionStat(BaseClassModel):
    rejected: int
    resubmitted: int
    approved: int


class ProjectVisitStat(BaseClassModel):
    project_id: str
    name: str
    visits: int


class VisitStat(BaseClassModel):
    days: int
    gallery: int
    projects: int
    top: list[ProjectVisitStat]


class ProjectStats(BaseClassModel):
    events: list[EventRateStat]
    months: list[MonthStat]
    review_time: ReviewTimeStat
    resubmissions: ResubmissionStat
    visits: VisitStat


# ---------- building them ----------


def person(member: Members) -> ProjectPerson:
    return ProjectPerson(id=None if member.deleted_at else member.id, name=member.public_name)


def image(row: ProjectImages) -> ProjectImage:
    return ProjectImage(id=row.id, url=project_images.url(row), width=row.width, height=row.height)


def event(row: Events) -> ProjectEvent:
    return ProjectEvent(id=row.id, name=row.name, image_url=row.image_url, start_date=row.start_datetime.date())


def _event(project: Projects) -> ProjectEvent:
    row: Events | None = project.event
    if row is None or row.status != EventsStatus.PUBLISHED:
        return ProjectEvent(id=None, name=rules.event_name(project))
    return event(row)


def department(project: Projects) -> ProjectDepartment | None:
    row = rules.department_of(project)
    return ProjectDepartment.model_validate(row) if row else None


def _saved_images(project: Projects) -> list[ProjectImage]:
    return [image(row) for row in project.images if row.position is not None]


def _card(project: Projects) -> dict:
    return {
        "id": project.id,
        "name": project.name,
        "type": project.type,
        "excerpt": project.excerpt,
        "cover": next(iter(_saved_images(project)), None),
        "event": _event(project),
        "department": department(project),
        "owner": person(project.owner),
        "teammates": [person(member) for member in project.teammates],
        "is_featured": project.featured_at is not None,
        "published_at": project.published_at,
    }


def _detail(project: Projects) -> dict:
    return {
        **_card(project),
        "content_html": project_content.to_html(project.content),
        "images": _saved_images(project),
        "references": project.references,
        "github_url": project.github_url,
        "edited_at": project.edited_at,
        "status": project.status,
        "is_hidden": project.hidden_at is not None,
    }


def card(project: Projects) -> ProjectCard:
    return ProjectCard(**_card(project))


def detail(project: Projects) -> ProjectDetail:
    return ProjectDetail(**_detail(project))


def own(project: Projects) -> OwnProject:
    review = rules.last_round(project)
    return OwnProject(
        **_detail(project),
        content=project.content,
        submitted_at=review.submitted_at if review else None,
        rejection_reason=review.reason if review and project.status == ProjectStatus.REJECTED else None,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def admin_row(project: Projects) -> AdminProjectRow:
    review = rules.last_round(project)
    return AdminProjectRow(
        **_card(project),
        status=project.status,
        is_hidden=project.hidden_at is not None,
        submitted_at=review.submitted_at if review else None,
        round=review.round if review else 0,
        edited_at=project.edited_at,
    )


def admin(project: Projects, access: Access) -> AdminProject:
    published = project.status == ProjectStatus.APPROVED
    return AdminProject(
        **_detail(project),
        version=project.version,
        owner_full_name=project.owner.name,
        reviews=[
            ProjectReviewRound(
                round=row.round,
                submitted_at=row.submitted_at,
                decision=row.decision,
                reason=row.reason,
                decided_by=row.decider.name if row.decider else None,
                decided_at=row.decided_at,
            )
            for row in project.rounds
        ],
        can=ProjectActions(
            review=project.status == ProjectStatus.PENDING and rules.can_review(access, project),
            hide=published and rules.can_hide(access, project),
            feature=rules.is_public(project) and access.can(Perm.PROJECTS_FEATURE),
            delete=access.can(Perm.PROJECTS_DELETE),
        ),
    )

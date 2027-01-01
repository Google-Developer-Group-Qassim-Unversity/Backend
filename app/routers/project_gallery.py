"""The project gallery's switch, for Admin's settings. Both sites read it to know whether to mention projects."""

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel

from app.DB import project_gallery as queries
from app.dependencies import DB
from app.helpers import CurrentMember
from app.leaderboard_cache import refresh_projects_cache
from app.services import event_pipeline_clock as clock
from app.services import project_gallery
from app.services.permissions.catalogue import Perm
from app.services.permissions.guards import Require

router = APIRouter(prefix="/project-gallery", tags=["Project gallery"])


class ProjectGallerySwitch(BaseModel):
    enabled: bool


@router.get("", status_code=status.HTTP_200_OK, response_model=ProjectGallerySwitch)
def get_project_gallery(session: DB):
    """Public: the Website asks before it knows who is visiting."""
    return ProjectGallerySwitch(enabled=project_gallery.is_on(session))


@router.put(
    "",
    status_code=status.HTTP_200_OK,
    response_model=ProjectGallerySwitch,
    dependencies=[Depends(Require(Perm.SETTINGS_PROJECT_GALLERY))],
)
def set_project_gallery(body: ProjectGallerySwitch, member: CurrentMember, session: DB):
    """Show or hide the whole gallery. Nothing in it is deleted."""
    queries.set_switch(session, body.enabled, member.id, clock.now())
    session.commit()
    refresh_projects_cache()
    return ProjectGallerySwitch(enabled=project_gallery.is_on(session))

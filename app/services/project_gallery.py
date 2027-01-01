"""Whether the club has a project gallery at all. Off hides it everywhere and deletes nothing.

Every gallery email is sent by a ``/projects`` route, so refusing those routes also stops the emails.
"""

import logging

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.DB import project_gallery as queries
from app.dependencies import DB

logger = logging.getLogger(__name__)


def is_on(session: Session) -> bool:
    """A switch that can't be read counts as off."""
    try:
        return queries.is_enabled(session)
    except SQLAlchemyError:
        logger.exception("Could not read the project gallery's switch")
        session.rollback()
        return False


def require_gallery_on(session: DB) -> None:
    """Answers what an unknown address gets. On the router, so it runs before anyone is asked to sign in."""
    if not is_on(session):
        raise HTTPException(status_code=404, detail="Not Found")

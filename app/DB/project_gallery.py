"""The project gallery's switch."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.DB.schema import FeatureSwitches

NAME = "project-gallery"


def is_enabled(session: Session) -> bool:
    """False as well when the row is missing."""
    return bool(session.scalar(select(FeatureSwitches.enabled).where(FeatureSwitches.name == NAME)))


def set_switch(session: Session, enabled: bool, member_id: int, now: datetime) -> None:
    switch = session.get(FeatureSwitches, NAME)
    if switch is None:
        switch = FeatureSwitches(name=NAME)
        session.add(switch)
    switch.enabled, switch.changed_by, switch.changed_at = int(enabled), member_id, now
    session.flush()

"""The account expiry reminder's switch, for Admin's settings, and the Website's notice (GDG-51)."""

from datetime import datetime

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel

from app.DB import expiry_reminders as queries
from app.dependencies import DB
from app.exceptions import ClerkNotConfigured, ClerkUnavailable
from app.helpers import CurrentMember
from app.services import event_pipeline_clock as clock
from app.services import expiry_reminders
from app.services.permissions.catalogue import Perm
from app.services.permissions.guards import Require

router = APIRouter(prefix="/expiry-reminder", tags=["Expiry reminder"])

SwitchHolder = Depends(Require(Perm.SETTINGS_EXPIRY_REMINDER))


class ExpiryReminderResponse(BaseModel):
    enabled: bool
    changed_at: datetime | None
    # How many members would get an email today. None when Clerk couldn't say who has connected an account.
    reach: int | None


class ExpiryReminderUpdate(BaseModel):
    enabled: bool


class ExpiryNoticeResponse(BaseModel):
    show: bool


def _response(session: DB) -> ExpiryReminderResponse:
    switch = queries.get_switch(session)
    try:
        reach = expiry_reminders.count_reach(session)
    except (ClerkNotConfigured, ClerkUnavailable):
        reach = None
    return ExpiryReminderResponse(enabled=bool(switch.enabled), changed_at=switch.changed_at, reach=reach)


@router.get("", status_code=status.HTTP_200_OK, response_model=ExpiryReminderResponse, dependencies=[SwitchHolder])
def get_expiry_reminder(session: DB):
    return _response(session)


@router.put("", status_code=status.HTTP_200_OK, response_model=ExpiryReminderResponse, dependencies=[SwitchHolder])
def set_expiry_reminder(body: ExpiryReminderUpdate, member: CurrentMember, session: DB):
    """Turn the emails and the Website's notice on or off together."""
    queries.set_switch(session, body.enabled, member.id, clock.now())
    session.commit()
    return _response(session)


@router.get("/me", status_code=status.HTTP_200_OK, response_model=ExpiryNoticeResponse)
def get_my_expiry_notice(member: CurrentMember, session: DB):
    """Whether the caller is near graduation while the reminder is on. The Website checks how they sign in."""
    show = expiry_reminders.show_notice(session, member)
    session.commit()
    return ExpiryNoticeResponse(show=show)

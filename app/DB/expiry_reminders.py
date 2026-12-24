"""The account expiry reminder's switch, who may need one, and who got one."""

from datetime import date, datetime

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.DB.schema import AutomaticEmails, ExpiryReminders, MemberProfiles, Members

NAME = "account-expiry"


def get_switch(session: Session) -> AutomaticEmails:
    return session.scalars(select(AutomaticEmails).where(AutomaticEmails.name == NAME)).one()


def set_switch(session: Session, enabled: bool, member_id: int, now: datetime) -> AutomaticEmails:
    switch = get_switch(session)
    switch.enabled, switch.changed_by, switch.changed_at = int(enabled), member_id, now
    session.flush()
    return switch


def claim_run(session: Session, day: date) -> AutomaticEmails | None:
    """The switch, when it is on and ``day``'s run is still to be done; the caller's commit takes the run.
    None as well while another worker is taking it."""
    switch = session.scalars(
        select(AutomaticEmails)
        .where(
            AutomaticEmails.name == NAME,
            AutomaticEmails.enabled == 1,
            or_(AutomaticEmails.last_run_on.is_(None), AutomaticEmails.last_run_on < day),
        )
        .with_for_update(skip_locked=True)
    ).first()
    if switch is not None:
        switch.last_run_on = day
        session.flush()
    return switch


def get_signed_in_members(session: Session) -> list[tuple[Members, str | None]]:
    """Every member with a sign-in, and what their card says they are (``graduate``, ``student``)."""
    rows = session.execute(
        select(Members, MemberProfiles.user_status)
        .outerjoin(MemberProfiles, MemberProfiles.member_id == Members.id)
        .where(Members.clerk_user_id.is_not(None), Members.deleted_at.is_(None))
        .order_by(Members.id)
    )
    return [(member, status) for member, status in rows]


def get_card_status(session: Session, member_id: int) -> str | None:
    return session.scalar(select(MemberProfiles.user_status).where(MemberProfiles.member_id == member_id))


def get_sent(session: Session) -> dict[int, tuple[int, datetime]]:
    """member id -> the number of their last reminder, and when it went out."""
    rows = session.execute(
        select(ExpiryReminders.member_id, func.max(ExpiryReminders.number), func.max(ExpiryReminders.sent_at)).group_by(
            ExpiryReminders.member_id
        )
    )
    return {member_id: (number, sent_at) for member_id, number, sent_at in rows}


def add_reminder(session: Session, member_id: int, number: int, now: datetime) -> None:
    session.add(ExpiryReminders(member_id=member_id, number=number, sent_at=now))
    session.flush()


def delete_reminder(session: Session, member_id: int, number: int) -> None:
    session.execute(
        delete(ExpiryReminders).where(ExpiryReminders.member_id == member_id, ExpiryReminders.number == number)
    )

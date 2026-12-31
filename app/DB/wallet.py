import uuid
from datetime import datetime
from typing import Optional, Tuple

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.DB.schema import MemberProfiles, MemberProfilesNameLanguage, Members
from app.services.permissions.access import resolve_access


# A card switch the member never set reads as this: the public card's rule (``GET /wallet/{uuid}``).
CARD_VISIBILITY_DEFAULTS: dict[str, bool] = {
    "showPhone": False,
    "showEmail": False,
    "showAcademic": True,
    "showBio": True,
}


def card_visibility(profile: MemberProfiles | None) -> dict[str, bool]:
    """The member's four card switches (``showPhone``, ``showEmail``, ``showAcademic``, ``showBio``).

    No profile row, or a switch never saved, reads as ``CARD_VISIBILITY_DEFAULTS``.
    """
    saved = profile.visibility if profile is not None else None
    if not isinstance(saved, dict):
        saved = {}
    return {key: bool(saved.get(key, default)) for key, default in CARD_VISIBILITY_DEFAULTS.items()}


def is_member_staff(session: Session, member: Members) -> bool:
    """Whether the member gets the admin card: staff, i.e. on this semester's roster or a super admin."""
    return resolve_access(session, member).is_staff


def get_or_create_member_profile(session: Session, member_id: int) -> MemberProfiles:
    """
    Retrieves the existing MemberProfiles for a member, or creates one with a permanent unique UUID.
    """
    stmt = select(MemberProfiles).where(MemberProfiles.member_id == member_id)
    profile = session.scalars(stmt).first()

    if profile:
        return profile

    new_uuid = uuid.uuid4().hex
    default_visibility = {
        "showPhone": False,
        "showEmail": False,
        "showAcademic": True,
        "showBio": True,
        "academicConfigured": False,
    }

    new_profile = MemberProfiles(
        member_id=member_id,
        uuid=new_uuid,
        custom_name=None,
        theme_id="gdg-blue",
        name_language=MemberProfilesNameLanguage.AR,
        user_status=None,
        education_level=None,
        institution=None,
        major=None,
        study_year_or_level=None,
        bio="",
        social_links=[],
        visibility=default_visibility,
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )
    session.add(new_profile)
    session.flush()
    return new_profile


def get_public_profile_by_uuid(session: Session, profile_uuid: str) -> Optional[Tuple[Members, MemberProfiles, bool]]:
    """
    Retrieves a member and their profile by public UUID.
    Returns (member, profile, is_admin) or None if not found.
    """
    stmt = select(MemberProfiles).options(joinedload(MemberProfiles.member)).where(MemberProfiles.uuid == profile_uuid)
    profile = session.scalars(stmt).first()
    if not profile or not profile.member:
        return None

    member = profile.member
    is_admin = is_member_staff(session, member)
    return member, profile, is_admin


def update_member_profile(
    session: Session,
    member_id: int,
    custom_name: Optional[str] = None,
    theme_id: Optional[str] = None,
    name_language: Optional[str] = None,
    user_status: Optional[str] = None,
    education_level: Optional[str] = None,
    institution: Optional[str] = None,
    major: Optional[str] = None,
    study_year_or_level: Optional[str] = None,
    bio: Optional[str] = None,
    social_links: Optional[list] = None,
    visibility: Optional[dict] = None,
) -> MemberProfiles:
    """
    Updates the profile and academic fields for a member.
    """
    profile = get_or_create_member_profile(session, member_id)

    if custom_name is not None:
        profile.custom_name = custom_name.strip() if custom_name else None

    if theme_id is not None:
        profile.theme_id = theme_id

    if name_language is not None:
        lang_str = str(name_language).lower()
        if lang_str in ("ar", "en"):
            profile.name_language = MemberProfilesNameLanguage.AR if lang_str == "ar" else MemberProfilesNameLanguage.EN

    if user_status is not None:
        profile.user_status = user_status

    if education_level is not None:
        profile.education_level = education_level

    if institution is not None:
        profile.institution = institution

    if major is not None:
        profile.major = major

    if study_year_or_level is not None:
        profile.study_year_or_level = study_year_or_level

    if bio is not None:
        profile.bio = bio

    if social_links is not None:
        profile.social_links = social_links

    if visibility is not None:
        current_vis = dict(profile.visibility or {})
        current_vis.update(visibility)
        profile.visibility = current_vis

    if user_status in ("student", "graduate"):
        current_vis = dict(profile.visibility or {})
        current_vis["academicConfigured"] = True
        profile.visibility = current_vis

    profile.updated_at = datetime.now()
    session.flush()
    return profile


def sync_card_studies(session: Session, member: Members, old_college: str | None, old_level: int | None) -> None:
    """Move the card's copies of the member's college and level along with the member.

    Onboarding copies the college to the card, and the Website's card editor used to copy the level and the major
    too. Only a value that still equals the member's old one is a copy; anything else was typed and stays.
    """
    profile = session.scalars(select(MemberProfiles).where(MemberProfiles.member_id == member.id)).first()
    if profile is None:
        return
    if old_college and member.uni_college != old_college:
        if profile.institution == old_college:
            profile.institution = member.uni_college
        if profile.major == old_college:
            profile.major = None
    if old_level and member.uni_level != old_level and profile.study_year_or_level == f"المستوى {old_level}":
        profile.study_year_or_level = None
    session.flush()

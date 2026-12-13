import logging
import re
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from sqlalchemy import Select, and_, func, or_, select, update

from app.exceptions import EventNotFound
from .schema import (
    EventsLevel,
    Events,
    EventsContentLinkKind,
    Bonuses,
    EventsLocationType,
    EventsMeetingUrlVisibility,
    EventsStatus,
    FormRegistrationStatus,
    Forms,
    FormType,
    MembersLogs,
    Submissions,
    t_open_events,
    Logs,
    DepartmentsLogs,
    Actions,
    Departments,
    EventContentLinks,
)
from app.routers.models import Events_model
from app.config import config
from app.helpers import get_effective_date
from app.semesters import semester_for_event
from app.DB.bonuses import follow_event_bonuses
from app.services import event_lifecycle, event_pipeline_clock
from datetime import datetime, timedelta

if TYPE_CHECKING:
    from app.routers.models import CreateEventContentLink_model, UpdateEventContentLink_model

logger = logging.getLogger(__name__)


def _attach_forms_and_lifecycle(
    session: Session, events: list[Events], local_now: datetime | None = None
) -> list[Events]:
    """Attach derived ``phase`` and lean form/registration metadata in one batched query (zero N+1)."""
    if not events:
        return events
    now = event_lifecycle.riyadh_now() if local_now is None else local_now
    event_ids = [event.id for event in events if event.id is not None]
    forms_by_event: dict[int, Forms] = {}
    if event_ids:
        forms = session.scalars(select(Forms).where(Forms.event_id.in_(event_ids))).all()
        forms_by_event = {form.event_id: form for form in forms}
    for event in events:
        event_lifecycle.attach_event_form_lifecycle(event, forms_by_event.get(event.id), now)
    return events


def attach_form_and_lifecycle_of_event(session: Session, event: Events, local_now: datetime | None = None) -> Events:
    """Attach derived ``phase`` and lean form/registration metadata for a single event."""
    _attach_forms_and_lifecycle(session, [event], local_now)
    return event


def get_events(session: Session):
    """The whole events table, newest first - the leaderboard app's full array."""
    statement = select(Events)
    statement = statement.order_by(Events.start_datetime.desc())
    events = list(session.scalars(statement).all())
    attach_published_content_links_of_all_events(session, events)
    _attach_departments(session, events)
    _attach_forms_and_lifecycle(session, events)
    return events


def get_open_events(session: Session):
    local_now = event_lifecycle.riyadh_now()
    statement = (
        select(t_open_events)
        .where(t_open_events.c.end_datetime >= local_now)
        .order_by(t_open_events.c.start_datetime.asc(), t_open_events.c.id.asc())
    )
    results = session.execute(statement).all()
    rows = []
    for row in results:
        item = dict(row._mapping)
        item["phase"] = event_lifecycle.compute_phase(item["start_datetime"], item["end_datetime"], local_now)
        eff = event_lifecycle.effective_registration_status_from_values(
            event_status=item["status"],
            end_datetime=item["end_datetime"],
            form_type=item["form_type"],
            registration_status=item["registration_status"],
            local_now=local_now,
        )
        item["effective_registration_status"] = eff
        item["is_registration_open"] = eff == "open"
        vis = item.get("meeting_url_visibility")
        item["meeting_url"] = event_lifecycle.visible_meeting_url(item.get("meeting_url"), vis)
        rows.append(item)
    return rows


def get_events_by_semester(session: Session, semester_id: str):
    statement = select(Events).where(Events.semester_id == semester_id).order_by(Events.start_datetime.desc())
    events = list(session.scalars(statement).all())
    attach_published_content_links_of_semester(session, events, semester_id)
    _attach_departments(session, events)
    _attach_forms_and_lifecycle(session, events)
    return events


def _apply_event_filters(
    stmt,
    semester_id=None,
    status=None,
    search=None,
    exclude_custom=False,
    phase=None,
    registration_status=None,
    local_now: datetime | None = None,
):
    """Shared WHERE clauses for the paginated list: optional semester, status,
    schedule phase, effective registration status, custom exclusion, and name search.
    Applied to both the page query and its count."""
    now = event_lifecycle.riyadh_now() if local_now is None else local_now
    if semester_id is not None:
        stmt = stmt.where(Events.semester_id == semester_id)
    if status is not None:
        stmt = stmt.where(Events.status == EventsStatus(status))
    if search and search.strip():
        stmt = stmt.where(Events.name.like(f"%{search.strip()}%"))
    # ``exclude_custom`` is kept as an accepted parameter for backward compatibility;
    # custom bonuses now live in ``bonuses`` so ``events`` only holds real events.
    _ = exclude_custom
    if phase == "upcoming":
        stmt = stmt.where(Events.start_datetime > now)
    elif phase == "live":
        stmt = stmt.where(and_(Events.start_datetime <= now, Events.end_datetime >= now))
    elif phase == "ended":
        stmt = stmt.where(Events.end_datetime < now)
    if registration_status is not None:
        stmt = stmt.outerjoin(Forms, Forms.event_id == Events.id)
        has_form = and_(Forms.id.is_not(None), Forms.form_type != FormType.NONE)
        if registration_status == "none":
            stmt = stmt.where(or_(Forms.id.is_(None), Forms.form_type == FormType.NONE))
        elif registration_status == "closed":
            stmt = stmt.where(
                has_form,
                or_(
                    Events.status == EventsStatus.CANCELLED,
                    and_(
                        Events.status != EventsStatus.DRAFT,
                        or_(Events.end_datetime < now, Forms.registration_status == FormRegistrationStatus.CLOSED),
                    ),
                ),
            )
        elif registration_status == "not_open":
            stmt = stmt.where(
                has_form,
                Events.status != EventsStatus.CANCELLED,
                or_(
                    Events.status == EventsStatus.DRAFT,
                    and_(Events.end_datetime >= now, Forms.registration_status == FormRegistrationStatus.NOT_OPEN),
                ),
            )
        elif registration_status == "open":
            stmt = stmt.where(
                has_form,
                Events.status == EventsStatus.PUBLISHED,
                Events.end_datetime >= now,
                Forms.registration_status == FormRegistrationStatus.OPEN,
            )
    return stmt


def count_events(
    session: Session,
    semester_id=None,
    status=None,
    search=None,
    exclude_custom=False,
    phase=None,
    registration_status=None,
    local_now: datetime | None = None,
) -> int:
    stmt = _apply_event_filters(
        select(func.count()).select_from(Events),
        semester_id=semester_id,
        status=status,
        search=search,
        exclude_custom=exclude_custom,
        phase=phase,
        registration_status=registration_status,
        local_now=local_now,
    )
    return session.scalar(stmt) or 0


def get_events_paginated(
    session: Session,
    limit: int,
    offset: int,
    semester_id=None,
    status=None,
    search=None,
    exclude_custom=False,
    phase=None,
    registration_status=None,
    local_now: datetime | None = None,
):
    now = event_lifecycle.riyadh_now() if local_now is None else local_now
    stmt = _apply_event_filters(
        select(Events),
        semester_id=semester_id,
        status=status,
        search=search,
        exclude_custom=exclude_custom,
        phase=phase,
        registration_status=registration_status,
        local_now=now,
    )
    # newest first, id as the deterministic tiebreaker for stable page edges.
    stmt = stmt.order_by(Events.start_datetime.desc(), Events.id.desc()).offset(offset).limit(limit)
    events = list(session.scalars(stmt).all())
    if not events:
        return events
    _attach_department_and_attendance(session, events)
    _attach_forms_and_lifecycle(session, events, now)
    return events


def _attach_departments(session: Session, events: list[Events]) -> list[Events]:
    """Annotate events with their department (first department log) in one grouped query."""
    if not events:
        return events
    by_id = {event.id: event for event in events if event.id is not None}
    if not by_id:
        return events

    dept_stmt = (
        select(
            Logs.event_id,
            Departments.id.label("department_id"),
            Departments.name.label("department_name"),
            Departments.ar_name.label("department_ar_name"),
        )
        .select_from(Logs)
        .join(DepartmentsLogs, DepartmentsLogs.log_id == Logs.id)
        .join(Departments, Departments.id == DepartmentsLogs.department_id)
        .where(Logs.event_id.in_(by_id))
        .group_by(Logs.event_id, Departments.id)
    )
    for row in session.execute(dept_stmt).all():
        event = by_id.get(row.event_id)
        if event and getattr(event, "department_id", None) is None:
            event.department_id = row.department_id
            event.department_name = row.department_name
            event.department_ar_name = row.department_ar_name

    return events


def _attach_department_and_attendance(session: Session, events: list[Events]) -> list[Events]:
    """Annotate one page's worth of events with their department and distinct
    attendee count. Two grouped queries for the whole page - no N+1."""
    _attach_departments(session, events)
    by_id = {event.id: event for event in events if event.id is not None}
    if not by_id:
        return events

    # Distinct members who attended any day of the event.
    att_stmt = (
        select(Logs.event_id, func.count(func.distinct(MembersLogs.member_id)).label("attendance_count"))
        .select_from(Logs)
        .join(MembersLogs, MembersLogs.log_id == Logs.id)
        .where(Logs.event_id.in_(by_id))
        .group_by(Logs.event_id)
    )
    for row in session.execute(att_stmt).all():
        event = by_id.get(row.event_id)
        if event:
            event.attendance_count = row.attendance_count

    return events


def get_actions_by_event_id(session: Session, event_id: int):
    stmt = (
        select(
            Actions.id.label("action_id"),
            Actions.ar_action_name,
            Departments.ar_name.label("department_ar_name"),
            Departments.id.label("department_id"),
        )
        .select_from(Events)
        .join(Logs, Events.id == Logs.event_id)
        .join(Actions, Logs.action_id == Actions.id)
        .outerjoin(DepartmentsLogs, Logs.id == DepartmentsLogs.log_id)
        .outerjoin(Departments, DepartmentsLogs.department_id == Departments.id)
        .where(Events.id == event_id)
        .group_by(Actions.id, Actions.ar_action_name, Departments.ar_name, Departments.id, Events.id)
        .order_by(Actions.id.asc())
    )
    row = session.execute(stmt).all()
    if not row:
        return None
    return [dict(row._mapping) for row in row]


def get_event_department_ids(session: Session, event_id: int) -> set[int]:
    """The departments an event belongs to: those on its department logs. Usually one."""
    return set(
        session.scalars(
            select(DepartmentsLogs.department_id)
            .join(Logs, Logs.id == DepartmentsLogs.log_id)
            .where(Logs.event_id == event_id)
            .distinct()
        ).all()
    )


def get_event_by_id(session: Session, event_id: int, *, for_update: bool = False):
    """The plain event row, for the ~15 internal callers that only read its
    fields - no content-link query. Serializing payloads attach them at the
    route layer (see attach_published_content_links_of_event)."""
    statement = select(Events).where(Events.id == event_id)
    if for_update:
        statement = statement.with_for_update()
    event = session.scalars(statement).first()
    if not event:
        raise EventNotFound(event_id)
    return event


# ---------- event content links ----------


def attach_published_content_links_of_all_events(session: Session, events: list[Events]):
    """``GET /events`` without a filter returns every event row, so every
    published link belongs to one of them - the links are selected straight
    off the table, no event-id list shipped with the query."""
    return _attach_published_content_links(
        session,
        events,
        select(EventContentLinks).where(EventContentLinks.published == True),  # noqa: E712
    )


def attach_published_content_links_of_semester(session: Session, events: list[Events], semester_id: str):
    """``GET /events?semester=…`` returns one semester's events; joining the
    links through their event keeps the query to a WHERE instead of an id
    list that grows with the table."""
    stmt = (
        select(EventContentLinks)
        .join(Events, Events.id == EventContentLinks.event_id)
        .where(Events.semester_id == semester_id, EventContentLinks.published == True)  # noqa: E712
    )
    return _attach_published_content_links(session, events, stmt)


def attach_published_content_links_of_event(session: Session, event: Events):
    """One event, e.g. ``GET /events/{id}``: a plain WHERE on its own id."""
    stmt = (
        select(EventContentLinks).where(EventContentLinks.event_id == event.id, EventContentLinks.published == True)  # noqa: E712
    )
    return _attach_published_content_links(session, [event], stmt)


def _attach_published_content_links(session: Session, events: list[Events], stmt: Select):
    """Set each event's ``content_links`` - its published rows only - in one
    grouped query for the whole batch (one extra SELECT per response, never
    one per event). The full set (drafts included) is an admin concern and is
    read via get_event_content_links, never attached onto an event that a
    serializer could pick up.

    Only call this right before serializing: the public server-side filter is
    what keeps drafts away from the leaderboard app, and every call site is
    payload-building code. The statement passed in must select exactly the
    published rows of the batch's events - that is what the three wrappers
    above build.
    """
    if not events:
        return
    links_by_event: dict[int, list[EventContentLinks]] = {}
    stmt = stmt.order_by(EventContentLinks.created_at, EventContentLinks.id)
    links = session.scalars(stmt).all()
    for link in links:
        set_download_url(link)
        links_by_event.setdefault(link.event_id, []).append(link)
    for event in events:
        if event.id is not None:
            event.content_links = links_by_event.get(event.id, [])


# Google's public direct-download endpoint: the URL the Drive web app itself
# produces for "download anyway", live-verified against public files (200,
# application/octet-stream). The Drive API's documented equivalent
# (files.get?alt=media) needs an access token, so it is not usable by a public
# web page - this one is, for links that are public by design.
# Note: For files approaching the 100MB ceiling, Google may present an HTML virus-scan warning interstitial instead of the raw blob.
_DRIVE_DOWNLOAD_URL = "https://drive.usercontent.google.com/download?id={file_id}&export=download"

_DRIVE_FILE_ID_RE = r"[A-Za-z0-9_-]+"


def _drive_file_id_from_url(url: str) -> str | None:
    """The Drive file id a public share link points at, or None.

    Recognizes only the shapes that carry a plain file: ``drive.google.com
    .com/file/d/<ID>`` and the ``uc?id=<ID>`` export form. Google-hosted
    editors (docs/document/presentation/...) open a viewer, not a file blob,
    so they stay Open-only. Never raises: a malformed URL is simply not a
    download - the modal keeps an Open action and nothing breaks."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        path = parts.path or ""
        if host == "drive.google.com":
            if match := re.match(rf"^/file/d/({_DRIVE_FILE_ID_RE})", path):
                return match.group(1)
        if host in ("drive.google.com", "docs.google.com") and path.rstrip("/") == "/uc":
            file_id = parse_qs(parts.query).get("id", [""])[0]
            if re.fullmatch(_DRIVE_FILE_ID_RE, file_id):
                return file_id
        return None
    except Exception:
        return None


def drive_download_url(link: EventContentLinks) -> str | None:
    """The public direct-download URL sent to the website as ``download_url``,
    or None when there is not one. ``drive_file_id`` (Phase 2's upload flow)
    wins over URL parsing when both exist; a link that is not a Drive file
    (YouTube, other hosts, a malformed URL) yields None.

    Recordings never carry one, even when their URL is a Drive file: nobody
    watches (or wants) an unseen video downloaded to their device - recordings
    stay Open-only."""
    try:
        if link.kind == EventsContentLinkKind.RECORDING:
            return None
        file_id = link.drive_file_id or _drive_file_id_from_url(link.url)
        if not file_id:
            return None
        return _DRIVE_DOWNLOAD_URL.format(file_id=file_id)
    except Exception:
        return None


def set_download_url(link: EventContentLinks) -> None:
    """Read-time derivation: the transient ``download_url`` rides the row into
    its serialization, never into the database."""
    link.download_url = drive_download_url(link)


def get_event_content_links(session: Session, event_id: int, published_only: bool) -> list[EventContentLinks]:
    stmt = (
        select(EventContentLinks)
        .where(EventContentLinks.event_id == event_id)
        .order_by(EventContentLinks.created_at, EventContentLinks.id)
    )
    if published_only:
        stmt = stmt.where(EventContentLinks.published == True)  # noqa: E712
    links = list(session.scalars(stmt).all())
    for link in links:
        set_download_url(link)
    return links


def get_all_linked_drive_file_ids(session: Session) -> set[str]:
    """Return all Google Drive file IDs that are already linked to any event content link."""
    stmt = select(EventContentLinks.drive_file_id, EventContentLinks.url)
    results = session.execute(stmt).all()
    file_ids: set[str] = set()
    for drive_file_id, url in results:
        if drive_file_id:
            file_ids.add(str(drive_file_id))
        elif url:
            extracted = _drive_file_id_from_url(url)
            if extracted:
                file_ids.add(extracted)
    return file_ids


def create_event_content_link(
    session: Session, event_id: int, link_data: "CreateEventContentLink_model", created_by: int | None = None
) -> EventContentLinks:
    link = EventContentLinks(
        event_id=event_id,
        label=link_data.label,
        url=link_data.url,
        kind=link_data.kind,
        published=link_data.published,
        published_at=event_pipeline_clock.now() if link_data.published else None,
        drive_file_id=getattr(link_data, "drive_file_id", None),
        created_by=created_by,
    )
    session.add(link)
    session.flush()
    return link


def get_content_link(session: Session, event_id: int, link_id: str) -> EventContentLinks | None:
    """Scoping by event_id keeps a link id from another event out."""
    return session.scalar(
        select(EventContentLinks).where(EventContentLinks.id == link_id, EventContentLinks.event_id == event_id)
    )


def is_content_link_label_taken(session: Session, event_id: int, label: str, exclude_id: str | None = None) -> bool:
    """A label names the link everywhere it is shown, so an event cannot hold
    two rows with the same name. Compared the way the database compares it -
    a plain ``=`` against the utf8mb4_0900_ai_ci column, case- and
    accent-insensitive - so the friendly pre-check and the unique index can
    never disagree. Values are trimmed by the validators before they get here.
    ``exclude_id`` keeps a row's own label from blocking its own edit."""
    stmt = (
        select(func.count())
        .select_from(EventContentLinks)
        .where(EventContentLinks.event_id == event_id, EventContentLinks.label == label.strip())
    )
    if exclude_id is not None:
        stmt = stmt.where(EventContentLinks.id != exclude_id)
    return bool(session.scalar(stmt))


def update_event_content_link(session: Session, existing: EventContentLinks, link_data: "UpdateEventContentLink_model"):
    """Apply the edit to the row the handler already fetched (404 handled
    there), applying only the present fields - a row is never cleared."""
    if link_data.label is not None:
        existing.label = link_data.label
    if link_data.url is not None:
        existing.url = link_data.url
    if link_data.kind is not None:
        existing.kind = link_data.kind
    if link_data.published is not None:
        if link_data.published and not existing.published:
            existing.published_at = event_pipeline_clock.now()
        elif not link_data.published:
            existing.published_at = None
        existing.published = link_data.published
    session.flush()
    return existing


def delete_event_content_link(session: Session, event_id: int, link_id: str) -> EventContentLinks | None:
    link = get_content_link(session, event_id, link_id)
    if not link:
        return None
    session.delete(link)
    session.flush()
    return link


def content_link_snapshot(link: EventContentLinks) -> dict:
    """The row as the event history records it: what an admin published,
    repointed or deleted, in the ``{"field": [before, after]}`` style."""
    return {"label": link.label, "url": link.url, "kind": link.kind.value, "published": bool(link.published)}


def is_duplicate_label_error(exc: IntegrityError) -> bool:
    """True only when MySQL error 1062 named our unique index uq_event_content_links_event_label."""
    args = getattr(exc.orig, "args", None) or ()
    if not args or args[0] != 1062:
        return False
    return "uq_event_content_links_event_label" in str(args[1])


def create_event(session: Session, event_data: Events_model, responsible_member_id: int, created_by: int):
    now = event_lifecycle.utc_now()
    status_enum = EventsStatus(event_data.status)
    new_event = Events(
        name=event_data.name,
        location_type=event_data.location_type,
        location=event_data.location,
        start_datetime=event_data.start_datetime,
        end_datetime=event_data.end_datetime,
        description=event_data.description,
        status=status_enum,
        level=EventsLevel(event_data.level or EventsLevel.BEGINNER),
        is_official=event_data.is_official,
        image_url=event_data.image_url,
        meeting_url=event_data.meeting_url,
        meeting_url_visibility=EventsMeetingUrlVisibility(event_data.meeting_url_visibility),
        semester_id=semester_for_event(session, event_data.end_datetime, event_data.semester_id).id,
        created_at=now,
        published_at=now if status_enum == EventsStatus.PUBLISHED else None,
        cancelled_at=now if status_enum == EventsStatus.CANCELLED else None,
        responsible_member_id=responsible_member_id,
        created_by=created_by,
    )
    session.add(new_event)
    session.flush()
    return new_event


def delete_event(session: Session, event_id: int):
    event = session.scalar(select(Events).where(Events.id == event_id))
    if not event:
        return None
    session.delete(event)
    session.flush()
    return event


def update_event(session: Session, event_id: int, event_data: Events_model, *, keep_meeting_url: bool = False):
    existing_event = session.scalar(select(Events).where(Events.id == event_id))
    if not existing_event:
        return None
    try:
        bonus_updates: dict[str, object] = {}
        # An explicit semester wins. Otherwise a new end date re-derives it, and
        # an unchanged one keeps whatever the event is already filed under.
        if event_data.semester_id is not None or event_data.end_datetime.date() != existing_event.end_datetime.date():
            semester_id = semester_for_event(session, event_data.end_datetime, event_data.semester_id).id
            if semester_id != existing_event.semester_id:
                existing_event.semester_id = semester_id
                bonus_updates["semester_id"] = semester_id
        if bonus_updates:
            session.execute(update(Bonuses).where(Bonuses.event_id == event_id).values(**bonus_updates))
        follow_event_bonuses(
            session,
            event_id,
            existing_event.name,
            event_data.name,
            existing_event.start_datetime,
            event_data.start_datetime,
        )
        existing_event.name = event_data.name
        existing_event.location_type = event_data.location_type
        existing_event.location = event_data.location
        existing_event.start_datetime = event_data.start_datetime
        existing_event.end_datetime = event_data.end_datetime
        existing_event.description = event_data.description
        old_status = existing_event.status
        new_status = EventsStatus(event_data.status)
        existing_event.status = new_status
        if new_status != old_status:
            now = event_lifecycle.utc_now()
            if new_status == EventsStatus.PUBLISHED:
                if existing_event.published_at is None:
                    existing_event.published_at = now
                existing_event.cancelled_at = None
            elif new_status == EventsStatus.CANCELLED:
                existing_event.cancelled_at = now
            elif new_status == EventsStatus.DRAFT:
                existing_event.cancelled_at = None
        if event_data.level is not None:
            existing_event.level = EventsLevel(event_data.level)
        existing_event.image_url = event_data.image_url
        # meeting_url is owned by update_event_meeting_url, and the edit form does not
        # carry it, so it otherwise survives untouched here. Except: once the event stops
        # being online, a leftover link must not silently reappear if it goes online again
        # (hybrid pipeline events stay ON_SITE with a Meet link and pass keep_meeting_url=True).
        if event_data.location_type != EventsLocationType.ONLINE and not keep_meeting_url:
            existing_event.meeting_url = None
        session.flush()
        return existing_event
    except IntegrityError as e:
        session.rollback()
        logger.warning("IntegrityError in update_event: %s", e)
        return -1


def update_event_meeting_url(
    session: Session, event_id: int, meeting_url: str | None, meeting_url_visibility: str | None = None
):
    event = session.scalar(select(Events).where(Events.id == event_id))
    if not event:
        return None
    event.meeting_url = meeting_url
    if meeting_url_visibility is not None:
        event.meeting_url_visibility = EventsMeetingUrlVisibility(meeting_url_visibility)
    session.flush()
    return event


def get_member_events(session: Session, member_id: int):
    from app.DB import bonuses as bonuses_queries

    local_now = event_lifecycle.riyadh_now()
    stmt = (
        select(Events, MembersLogs.date)
        .join(Logs, Events.id == Logs.event_id)
        .join(MembersLogs, MembersLogs.log_id == Logs.id)
        .where(MembersLogs.member_id == member_id, Events.status == EventsStatus.PUBLISHED)
        .order_by(Events.start_datetime.desc(), MembersLogs.date)
    )
    results = session.execute(stmt).all()

    events_map: dict[int, dict] = {}
    for event, att_date in results:
        if event.id not in events_map:
            events_map[event.id] = {"event": event, "dates": []}
        events_map[event.id]["dates"].append(att_date)

    accepted_event_ids = set(
        session.scalars(
            select(Forms.event_id)
            .join(Submissions, Submissions.form_id == Forms.id)
            .where(Submissions.member_id == member_id, Submissions.is_accepted == 1, Submissions.cancelled_at.is_(None))
        ).all()
    )

    threshold = config.ATTENDANCE_EARLY_HOURS_THRESHOLD
    attended = []
    for data in events_map.values():
        event = data["event"]
        raw_dates = data["dates"]
        event_dict = {col.name: getattr(event, col.name) for col in event.__table__.columns}
        event_dict["meeting_url"] = event_lifecycle.visible_meeting_url(
            event.meeting_url, event.meeting_url_visibility, is_accepted=event.id in accepted_event_ids
        )
        event_dict["phase"] = event_lifecycle.compute_phase(event.start_datetime, event.end_datetime, local_now)

        total_days = max((event.end_datetime - event.start_datetime).days + 1, 1)
        attended_set = {get_effective_date(d, threshold) for d in raw_dates}
        attendance_dates = []
        for day_offset in range(total_days):
            day = event.start_datetime.date() + timedelta(days=day_offset)
            attendance_dates.append(
                {"date": datetime.combine(day, datetime.min.time()), "attended": day in attended_set}
            )
        event_dict["attendance_dates"] = attendance_dates
        attended.append(event_dict)

    bonuses = bonuses_queries.get_member_public_bonuses(session, member_id)
    participated = [
        {
            "id": row["legacy_id"],
            "name": row["title"],
            "location_type": "none",
            "location": "none",
            "status": "published",
            "start_datetime": row["given_at"],
            "end_datetime": row["legacy_end_datetime"] or row["given_at"],
            "semester_id": row["semester_id"],
            "created_at": row["created_at"],
            "phase": event_lifecycle.compute_phase(
                row["given_at"], row["legacy_end_datetime"] or row["given_at"], local_now
            ),
        }
        for row in bonuses
    ]
    return attended, participated, bonuses

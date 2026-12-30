import logging
import re
from collections.abc import Iterable
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from sqlalchemy import Select, and_, func, not_, or_, select, update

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
    Submissions,
    t_open_events,
    Actions,
    Attendances,
    Departments,
    EventDays,
    EventPoints,
    EventPointsRecipient,
    EventContentLinks,
)
from app.routers.models import Events_model
from app.semesters import semester_for_event
from app.DB import attendances as attendance_queries, event_days
from app.DB.bonuses import follow_event_bonuses
from app.services import event_lifecycle, event_pipeline_clock
from collections.abc import Sequence
from datetime import datetime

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
    days: dict[int, list[EventDays]] = {}
    for day in session.scalars(
        select(EventDays).where(EventDays.event_id.in_([row.id for row in results])).order_by(EventDays.starts_at)
    ):
        days.setdefault(day.event_id, []).append(day)
    rows = []
    for row in results:
        item = dict(row._mapping)
        item["days"] = days[row.id]
        item["phase"] = event_lifecycle.compute_phase(
            item["start_datetime"], item["end_datetime"], local_now, item["days"]
        )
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
        stmt = stmt.where(or_(Events.start_datetime > now, event_lifecycle.between_separate_days_sql(now)))
    elif phase == "live":
        stmt = stmt.where(
            Events.start_datetime <= now,
            Events.end_datetime >= now,
            not_(event_lifecycle.between_separate_days_sql(now)),
        )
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
    """Annotate events with their department's names in one query."""
    department_ids = {event.department_id for event in events if event.department_id is not None}
    if not department_ids:
        return events
    departments = {d.id: d for d in session.scalars(select(Departments).where(Departments.id.in_(department_ids)))}
    for event in events:
        department = departments.get(event.department_id) if event.department_id is not None else None
        if department is not None:
            event.department_name = department.name
            event.department_ar_name = department.ar_name
    return events


def get_attendance_counts(session: Session, event_ids: Iterable[int]) -> dict[int, int]:
    """How many distinct members attended any day of each event, in one query. An event nobody attended is left out."""
    rows = session.execute(
        select(EventDays.event_id, func.count(func.distinct(Attendances.member_id)))
        .select_from(EventDays)
        .join(Attendances, Attendances.event_day_id == EventDays.id)
        .where(EventDays.event_id.in_(event_ids))
        .group_by(EventDays.event_id)
    )
    return {event_id: count for event_id, count in rows}


def _attach_department_and_attendance(session: Session, events: list[Events]) -> list[Events]:
    """Annotate one page's worth of events with their department and distinct
    attendee count. Two grouped queries for the whole page - no N+1."""
    _attach_departments(session, events)
    by_id = {event.id: event for event in events if event.id is not None}
    if not by_id:
        return events

    for event_id, count in get_attendance_counts(session, by_id).items():
        by_id[event_id].attendance_count = count

    return events


def get_actions_by_event_id(session: Session, event_id: int):
    """What the event pays for, the department's action first. Only the department's names a department."""
    rows = session.execute(
        select(EventPoints.recipient, Actions.id, Actions.ar_action_name, Departments.id, Departments.ar_name)
        .select_from(EventPoints)
        .join(Events, Events.id == EventPoints.event_id)
        .join(Actions, Actions.id == EventPoints.action_id)
        .outerjoin(
            Departments,
            and_(Departments.id == Events.department_id, EventPoints.recipient == EventPointsRecipient.DEPARTMENT),
        )
        .where(EventPoints.event_id == event_id)
    ).all()
    if not rows:
        return None
    return [
        {
            "action_id": action_id,
            "ar_action_name": ar_action_name,
            "department_id": department_id,
            "department_ar_name": department_ar_name,
        }
        for _, action_id, ar_action_name, department_id, department_ar_name in sorted(
            rows, key=lambda row: row[0] != EventPointsRecipient.DEPARTMENT
        )
    ]


def get_event_department_ids(session: Session, event_id: int) -> set[int]:
    """The department the event belongs to, if one is recorded."""
    return set(
        session.scalars(
            select(Events.department_id).where(Events.id == event_id, Events.department_id.is_not(None))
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


def create_event(
    session: Session,
    event_data: Events_model,
    responsible_member_id: int,
    created_by: int,
    *,
    department_id: int,
    days: Sequence[event_days.DaySpan],
):
    days = event_days.check(days)
    now = event_lifecycle.utc_now()
    status_enum = EventsStatus(event_data.status)
    new_event = Events(
        name=event_data.name,
        location_type=event_data.location_type,
        location=event_data.location,
        department_id=department_id,
        days=[EventDays(starts_at=day.starts_at, ends_at=day.ends_at) for day in days],
        description=event_data.description,
        status=status_enum,
        level=EventsLevel(event_data.level or EventsLevel.BEGINNER),
        is_official=event_data.is_official,
        image_url=event_data.image_url,
        meeting_url=event_data.meeting_url,
        meeting_url_visibility=EventsMeetingUrlVisibility(event_data.meeting_url_visibility),
        semester_id=semester_for_event(session, days[-1].ends_at, event_data.semester_id).id,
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
    attendance_queries.delete_for_event(session, event_id)
    session.delete(event)
    session.flush()
    return event


def update_event(
    session: Session,
    event_id: int,
    event_data: Events_model,
    days: Sequence[event_days.DaySpan],
    *,
    keep_meeting_url: bool = False,
):
    existing_event = session.scalar(select(Events).where(Events.id == event_id))
    if not existing_event:
        return None
    try:
        bonus_updates: dict[str, object] = {}
        # An explicit semester wins. Otherwise a new end date re-derives it, and
        # an unchanged one keeps whatever the event is already filed under.
        new_end = days[-1].ends_at
        if event_data.semester_id is not None or new_end.date() != existing_event.end_datetime.date():
            semester_id = semester_for_event(session, new_end, event_data.semester_id).id
            if semester_id != existing_event.semester_id:
                existing_event.semester_id = semester_id
                bonus_updates["semester_id"] = semester_id
        if bonus_updates:
            session.execute(update(Bonuses).where(Bonuses.event_id == event_id).values(**bonus_updates))
        follow_event_bonuses(
            session, event_id, existing_event.name, event_data.name, existing_event.start_datetime, days[0].starts_at
        )
        existing_event.name = event_data.name
        existing_event.location_type = event_data.location_type
        existing_event.location = event_data.location
        event_days.replace(session, existing_event, days)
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
        select(Events, Attendances.event_day_id)
        .join(EventDays, EventDays.event_id == Events.id)
        .join(Attendances, Attendances.event_day_id == EventDays.id)
        .where(Attendances.member_id == member_id, Events.status == EventsStatus.PUBLISHED)
        .order_by(Events.start_datetime.desc(), Events.id.desc())
    )
    results = session.execute(stmt).all()

    events_map: dict[int, dict] = {}
    for event, day_id in results:
        events_map.setdefault(event.id, {"event": event, "attended": set()})["attended"].add(day_id)

    accepted_event_ids = set(
        session.scalars(
            select(Forms.event_id)
            .join(Submissions, Submissions.form_id == Forms.id)
            .where(Submissions.member_id == member_id, Submissions.is_accepted == 1, Submissions.cancelled_at.is_(None))
        ).all()
    )

    attended = []
    for data in events_map.values():
        event = data["event"]
        event_dict = {col.name: getattr(event, col.name) for col in event.__table__.columns}
        event_dict |= {"start_datetime": event.start_datetime, "end_datetime": event.end_datetime, "days": event.days}
        event_dict["meeting_url"] = event_lifecycle.visible_meeting_url(
            event.meeting_url, event.meeting_url_visibility, is_accepted=event.id in accepted_event_ids
        )
        event_dict["phase"] = event_lifecycle.compute_phase(
            event.start_datetime, event.end_datetime, local_now, event.days
        )

        event_dict["attendance_dates"] = [
            {
                "event_day_id": day.id,
                "date": datetime.combine(day.starts_at.date(), datetime.min.time()),
                "attended": day.id in data["attended"],
            }
            for day in event.days
        ]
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

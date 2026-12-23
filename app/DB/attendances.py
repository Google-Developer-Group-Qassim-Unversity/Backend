"""Who attended which day of an event."""

from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.config import config
from app.DB.schema import AttendanceMethod, Attendances, EventDays, Events, Members
from app.helpers import get_effective_date
from app.routers.models import AttendanceDay_model, AttendanceRecord_model, EventPerson_model, Member_model


def record(
    session: Session, day: EventDays, member_id: int, method: AttendanceMethod, recorded_by: int | None = None
) -> Attendances | None:
    """The member attended this day. None when that is already recorded, also by a request racing this one."""
    exists = session.scalar(
        select(Attendances.id).where(Attendances.event_day_id == day.id, Attendances.member_id == member_id)
    )
    if exists is not None:
        return None
    row = Attendances(
        event_day_id=day.id,
        member_id=member_id,
        method=method,
        recorded_at=datetime.now().replace(microsecond=0),
        recorded_by=recorded_by,
    )
    try:
        with session.begin_nested():
            session.add(row)
    except IntegrityError as e:
        if "uq_attendances_day_member" in str(e.orig):
            return None
        raise
    return row


def remove(session: Session, day: EventDays, member_id: int) -> bool:
    row = session.scalar(
        select(Attendances).where(Attendances.event_day_id == day.id, Attendances.member_id == member_id)
    )
    if row is None:
        return False
    session.delete(row)
    session.flush()
    return True


def delete_for_event(session: Session, event_id: int) -> None:
    """Before the event itself goes: a day with attendance cannot be deleted."""
    days = select(EventDays.id).where(EventDays.event_id == event_id)
    session.execute(delete(Attendances).where(Attendances.event_day_id.in_(days)))


def member_ids_on_day(session: Session, day_id: str) -> set[int]:
    return set(session.scalars(select(Attendances.member_id).where(Attendances.event_day_id == day_id)).all())


def member_ids_of_event(session: Session, event_id: int) -> list[int]:
    """Everyone who attended any day of it."""
    return list(
        session.scalars(
            select(Attendances.member_id)
            .distinct()
            .join(EventDays, EventDays.id == Attendances.event_day_id)
            .where(EventDays.event_id == event_id)
        ).all()
    )


def has_attended(session: Session, event_id: int, member_id: int) -> bool:
    row = session.scalar(
        select(Attendances.id)
        .join(EventDays, EventDays.id == Attendances.event_day_id)
        .where(EventDays.event_id == event_id, Attendances.member_id == member_id)
        .limit(1)
    )
    return row is not None


def shipped_app_date(event: Events, day: EventDays, recorded_at: datetime | None) -> datetime:
    """An attendance as shipped iOS builds read it: one time, from which they work the day out again.

    They count days from the event's start and move a time before 06:00 to the
    day before, on both sides. The real time is sent when they would read the
    right day from it, and the day at the event's start time otherwise.
    """
    on_the_day = datetime.combine(day.starts_at.date(), event.start_datetime.time())
    threshold = config.ATTENDANCE_EARLY_HOURS_THRESHOLD
    if recorded_at is not None and get_effective_date(recorded_at, threshold) == get_effective_date(
        on_the_day, threshold
    ):
        return recorded_at
    return on_the_day


def for_event(
    session: Session, event: Events, day: EventDays | None = None, *, every_day: bool = False
) -> list[AttendanceRecord_model]:
    """Who attended, latest first, with the days each came. ``day``: only that day. ``every_day``: only who came to all.

    A deleted account is nobody's to list, count here or send a certificate to.
    Its attendance stays, so the events list's attendance_count still includes it.
    """
    by_id = {day.id: day for day in event.days}
    wanted = [day.id] if day is not None else list(by_id)
    rows = session.scalars(
        select(Attendances)
        .join(Members, Members.id == Attendances.member_id)
        .where(Attendances.event_day_id.in_(wanted), Members.deleted_at.is_(None))
        .options(joinedload(Attendances.member), joinedload(Attendances.recorder))
    ).all()
    by_member: dict[int, list[Attendances]] = {}
    for row in rows:
        by_member.setdefault(row.member_id, []).append(row)
    if every_day:
        by_member = {member_id: came for member_id, came in by_member.items() if len(came) == len(event.days)}

    records = []
    for came in by_member.values():
        came.sort(key=lambda row: by_id[row.event_day_id].starts_at)
        records.append(
            AttendanceRecord_model(
                Member=Member_model.model_validate(came[0].member),
                days=[
                    AttendanceDay_model(
                        event_day_id=row.event_day_id,
                        recorded_at=row.recorded_at,
                        method=row.method.value if row.method else None,
                        recorded_by=EventPerson_model(member_id=row.recorder.id, name=row.recorder.name)
                        if row.recorder
                        else None,
                    )
                    for row in came
                ],
                dates=sorted(
                    (shipped_app_date(event, by_id[row.event_day_id], row.recorded_at) for row in came), reverse=True
                ),
            )
        )
    records.sort(key=lambda record: (record.dates[0], record.Member.id or 0), reverse=True)
    return records

from sqlalchemy.orm import Session
from app.DB.schema import Events, Actions, DepartmentsLogs, Logs, Members, MembersLogs, Modifications, ModificationsType
from typing import Literal
from sqlalchemy import select, func, case, text
from json import loads
from datetime import datetime, timedelta
from app.routers.models import Member_model, AttendanceRecord_model
from app.config import config
from app.helpers import get_effective_date
from app.exceptions import ActionNotFound


def create_department_log(session: Session, department_id: int, log_id: int):
    new_department_log = DepartmentsLogs(department_id=department_id, log_id=log_id)
    session.add(new_department_log)
    session.flush()
    return new_department_log


def create_member_log(session: Session, member_id: int, log_id: int, date: datetime | None = None):
    if date is None:
        date = datetime.now()
    new_member_log = MembersLogs(member_id=member_id, log_id=log_id, date=date)
    session.add(new_member_log)
    session.flush()
    return new_member_log


def get_member_logs(session: Session, member_id: int, log_id: int):
    stmt = select(MembersLogs).where(MembersLogs.member_id == member_id, MembersLogs.log_id == log_id)
    member_logs = session.scalars(stmt).all()
    if not member_logs:
        return None
    return member_logs


def get_log_points(session: Session, log_id: int) -> int:
    """What one member's row on this log is worth: the log's snapshotted points plus its bonus or discount.

    The same rule as the points queries in app/DB/points.py.
    """
    base = session.scalar(select(Logs.points).where(Logs.id == log_id))
    modifier = session.scalar(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (Modifications.type == ModificationsType.DISCOUNT, -func.abs(Modifications.value)),
                        else_=func.abs(Modifications.value),
                    )
                ),
                0,
            )
        ).where(Modifications.log_id == log_id)
    )
    return int(base or 0) + int(modifier or 0)


def create_log(session: Session, event_id: int, action_id: int):
    """A log on the event for this action, worth the action's points as they are now (GDG-25)."""
    action = session.scalar(select(Actions).where(Actions.id == action_id))
    if not action:
        raise ActionNotFound(action_id)
    new_log = Logs(event_id=event_id, action_id=action_id, points=action.points)
    session.add(new_log)
    session.flush()
    return new_log


def set_log_points(session: Session, log: Logs, points: int) -> None:
    """Set an absolute total using the shared log's existing adjustment rows.

    The caller holds the event lock. Replacing the delta from the log's
    snapshotted base prevents repeated saves from accumulating bonuses or discounts.
    """
    set_log_adjustment(session, log, points - log.points)


def set_log_adjustment(session: Session, log: Logs, delta: int) -> None:
    """Replace the shared bonus/discount, so repeated saves never stack it."""
    modifications = list(session.scalars(select(Modifications).where(Modifications.log_id == log.id).with_for_update()))
    if delta:
        adjustment = modifications.pop(0) if modifications else Modifications(log_id=log.id)
        adjustment.type = ModificationsType.BONUS if delta > 0 else ModificationsType.DISCOUNT
        adjustment.value = abs(delta)
        session.add(adjustment)
    for modification in modifications:
        session.delete(modification)
    session.flush()


def create_modification(session: Session, log_id: int, type: Literal["bonus", "discount"], value: int):
    new_modification = Modifications(log_id=log_id, type=type, value=value)
    session.add(new_modification)
    session.flush()
    return new_modification


def get_attendable_logs(session: Session, event_id: int):
    # Production `actions` primary keys, pasted in, and meaningless in any other
    # database. Excludes 91 (twitter spaces have no attendance list). 108 is the
    # tournament participation action: tournaments did not take attendance until
    # GDG-47, where leaving it out 500'd every check-in for the event. See
    # docs/HARDCODED_ACTION_IDS.md before touching it.
    ATTENDABLE_ACTION_IDS = [76, 77, 78, 79, 87, 89, 108]
    stmt = select(Logs).where(Logs.event_id == event_id, Logs.action_id.in_(ATTENDABLE_ACTION_IDS))
    log = session.scalar(stmt)
    if not log:
        return None
    return log


def delete_department_logs_by_log_id(session: Session, log_id: int):
    stmt = select(DepartmentsLogs).where(DepartmentsLogs.log_id == log_id)
    department_logs = session.scalars(stmt).all()
    for dept_log in department_logs:
        session.delete(dept_log)
    session.flush()
    return len(department_logs)


def get_logs_by_event_id(session: Session, event_id: int):
    stmt = select(Logs).where(Logs.event_id == event_id)
    logs = session.scalars(stmt).all()
    return logs


def update_log_action_id(session: Session, log_id: int, new_action_id: int):
    """Move the log to another action, re-snapshotting the points from that action.

    Saving the same action again keeps the old snapshot, so re-saving an old
    event never pulls in points that changed after it happened (GDG-25).
    """
    stmt = select(Logs).where(Logs.id == log_id)
    log = session.scalar(stmt)
    if not log:
        return None
    if log.action_id == new_action_id:
        return log
    action = session.scalar(select(Actions).where(Actions.id == new_action_id))
    if not action:
        raise ActionNotFound(new_action_id)
    log.action_id = new_action_id
    log.points = action.points
    session.flush()
    return log


def get_department_id_from_log(session: Session, log_id: int):
    stmt = select(DepartmentsLogs).where(DepartmentsLogs.log_id == log_id)
    dept_log = session.scalar(stmt)
    if not dept_log:
        return None
    return dept_log.department_id


def get_department_logs_count(session: Session, log_id: int):
    stmt = select(DepartmentsLogs).where(DepartmentsLogs.log_id == log_id)
    department_logs = session.scalars(stmt).all()
    return len(department_logs)


def get_event_attendance(
    session: Session, event_id: int, day: Literal["all", "exclusive_all"] | int | None = None
) -> list[AttendanceRecord_model]:
    event = session.query(Events).filter(Events.id == event_id).first()
    if not event:
        return []

    event_days = (event.end_datetime - event.start_datetime).days + 1

    stmt = (
        select(Members, func.JSON_ARRAYAGG(MembersLogs.date).label("dates"))
        .select_from(Events)
        .join(Logs, Logs.event_id == Events.id)
        .join(MembersLogs, MembersLogs.log_id == Logs.id)
        .join(Members, Members.id == MembersLogs.member_id)
        # A deleted account is nobody's to list, count here or send a certificate to. Its
        # attendance rows stay, so the events list's attendance_count still includes it.
        .where(Events.id == event_id, Members.deleted_at.is_(None))
    )

    if isinstance(day, int):
        try:
            day_num = day
            if day_num > 0:
                threshold = config.ATTENDANCE_EARLY_HOURS_THRESHOLD
                target_date = event.start_datetime.date() + timedelta(days=day_num - 1)
                effective_date = case(
                    (
                        func.HOUR(MembersLogs.date) < threshold,
                        func.DATE(func.DATE_SUB(MembersLogs.date, text("INTERVAL 1 DAY"))),
                    ),
                    else_=func.DATE(MembersLogs.date),
                )
                stmt = stmt.where(effective_date == target_date)
        except (ValueError, TypeError):
            pass

    stmt = stmt.group_by(Members.id).order_by(func.MAX(MembersLogs.date).desc())

    rows = session.execute(stmt).all()
    result: list[AttendanceRecord_model] = []
    for row in rows:
        member = Member_model.model_validate(row.Members)
        dates = sorted(loads(row.dates) if row.dates else [], reverse=True)
        result.append(AttendanceRecord_model(Member=member, dates=dates))

    if day == "exclusive_all":
        result = [r for r in result if len(r.dates) == event_days]

    return result


def delete_n_department_logs(session: Session, log_id: int, count: int):
    stmt = select(DepartmentsLogs).where(DepartmentsLogs.log_id == log_id).limit(count)
    department_logs = session.scalars(stmt).all()
    for dept_log in department_logs:
        session.delete(dept_log)
    session.flush()
    return len(department_logs)


def get_custom_department_points_by_event(session: Session, event_id: int):
    """
    Retrieve all custom department points for a specific event.
    Returns logs with event, action, modification (if any), and department details.
    For predefined actions without modifications, points come from the log's snapshot of the action.
    """
    query = (
        session.query(
            Logs.id.label("log_id"),
            Events.id.label("event_id"),
            Events.name.label("event_name"),
            Events.start_datetime,
            Events.end_datetime,
            Actions.id.label("action_id"),
            Actions.action_name,
            Logs.points.label("action_points"),
            Modifications.type.label("mod_type"),
            Modifications.value.label("mod_value"),
            func.JSON_ARRAYAGG(DepartmentsLogs.department_id).label("department_ids"),
        )
        .join(Events, Logs.event_id == Events.id)
        .join(Actions, Logs.action_id == Actions.id)
        .outerjoin(Modifications, Logs.id == Modifications.log_id)
        .join(DepartmentsLogs, Logs.id == DepartmentsLogs.log_id)
        .filter(Events.id == event_id)
        .group_by(
            Logs.id,
            Events.id,
            Events.name,
            Events.start_datetime,
            Events.end_datetime,
            Actions.id,
            Actions.action_name,
            Logs.points,
            Modifications.type,
            Modifications.value,
        )
    )

    results = query.all()
    return [
        {
            "log_id": row.log_id,
            "event_id": row.event_id,
            "event_name": row.event_name,
            "start_datetime": row.start_datetime,
            "end_datetime": row.end_datetime,
            "action_id": row.action_id,
            "action_name": row.action_name,
            # If no modification, use action's points; otherwise use modification
            "mod_type": row.mod_type if row.mod_type else ("bonus" if row.action_points >= 0 else "discount"),
            "mod_value": row.mod_value if row.mod_value is not None else abs(row.action_points),
            "department_ids": loads(row.department_ids) if row.department_ids else [],
        }
        for row in results
    ]


def get_log_by_id(session: Session, log_id: int):
    """Get a specific log by its ID."""
    stmt = select(Logs).where(Logs.id == log_id)
    log = session.scalar(stmt)
    return log


def get_modification_by_log_id(session: Session, log_id: int):
    """Get modification for a specific log."""
    stmt = select(Modifications).where(Modifications.log_id == log_id)
    modification = session.scalar(stmt)
    return modification


def update_modification(session: Session, modification_id: int, mod_type: Literal["bonus", "discount"], value: int):
    """Update an existing modification."""
    stmt = select(Modifications).where(Modifications.id == modification_id)
    modification = session.scalar(stmt)
    if not modification:
        return None
    modification.type = ModificationsType(mod_type)
    modification.value = value
    session.flush()
    return modification


def delete_modification(session: Session, modification_id: int):
    """Delete a modification by its ID."""
    stmt = select(Modifications).where(Modifications.id == modification_id)
    modification = session.scalar(stmt)
    if not modification:
        return False
    session.delete(modification)
    session.flush()
    return True


def get_custom_member_points_by_event(session: Session, event_id: int):
    query = (
        session.query(
            Logs.id.label("log_id"),
            Events.id.label("event_id"),
            Events.name.label("event_name"),
            Events.start_datetime,
            Events.end_datetime,
            Actions.id.label("action_id"),
            Actions.action_name,
            Logs.points.label("action_points"),
            Modifications.type.label("mod_type"),
            Modifications.value.label("mod_value"),
            func.JSON_ARRAYAGG(MembersLogs.member_id).label("member_ids"),
        )
        .join(Events, Logs.event_id == Events.id)
        .join(Actions, Logs.action_id == Actions.id)
        .outerjoin(Modifications, Logs.id == Modifications.log_id)
        .join(MembersLogs, Logs.id == MembersLogs.log_id)
        .filter(Events.id == event_id)
        .group_by(
            Logs.id,
            Events.id,
            Events.name,
            Events.start_datetime,
            Events.end_datetime,
            Actions.id,
            Actions.action_name,
            Logs.points,
            Modifications.type,
            Modifications.value,
        )
    )

    results = query.all()
    return [
        {
            "log_id": row.log_id,
            "event_id": row.event_id,
            "event_name": row.event_name,
            "start_datetime": row.start_datetime,
            "end_datetime": row.end_datetime,
            "action_id": row.action_id,
            "action_name": row.action_name,
            "mod_type": row.mod_type if row.mod_type else ("bonus" if row.action_points >= 0 else "discount"),
            "mod_value": row.mod_value if row.mod_value is not None else abs(row.action_points),
            "member_ids": loads(row.member_ids) if row.member_ids else [],
        }
        for row in results
    ]


def set_member_logs(session: Session, log_id: int, member_ids) -> list[int]:
    """Make ``member_ids`` the members of a custom-points log; returns the ones added.

    Rows of members no longer on it go; a new member gets a row dated now.
    Members who stay keep their rows, and with them the day the points were
    given (the app's weekly summary counts points by it).
    """
    wanted = list(dict.fromkeys(member_ids))
    rows = session.scalars(select(MembersLogs).where(MembersLogs.log_id == log_id)).all()
    kept = set()
    for row in rows:
        if row.member_id in wanted:
            kept.add(row.member_id)
        else:
            session.delete(row)
    session.flush()
    added = [member_id for member_id in wanted if member_id not in kept]
    for member_id in added:
        create_member_log(session, member_id, log_id)
    return added


def delete_member_logs_by_log_id(session: Session, log_id: int):
    stmt = select(MembersLogs).where(MembersLogs.log_id == log_id)
    member_logs = session.scalars(stmt).all()
    for ml in member_logs:
        session.delete(ml)
    session.flush()
    return len(member_logs)


def delete_member_log(session: Session, member_id: int, log_id: int, target_date: datetime) -> bool:
    stmt = select(MembersLogs).where(MembersLogs.member_id == member_id, MembersLogs.log_id == log_id)
    member_logs = session.scalars(stmt).all()
    threshold = config.ATTENDANCE_EARLY_HOURS_THRESHOLD
    for ml in member_logs:
        log_effective = get_effective_date(ml.date, threshold)
        target_effective = get_effective_date(target_date, threshold)
        if log_effective == target_effective:
            session.delete(ml)
            session.flush()
            return True
    return False


def delete_log(session: Session, log_id: int):
    stmt = select(Logs).where(Logs.id == log_id)
    log = session.scalar(stmt)
    if not log:
        return False
    session.delete(log)
    session.flush()
    return True

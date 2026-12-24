"""Give events their days, and record attendance per member per day.

Replaces ``logs``, ``members_logs``, ``departments_logs`` and ``modifications`` with ``event_days``,
``attendances`` and ``event_points``, moves an event's department onto the event, and drops the stored
start and end of an event, which its days now say.

Everything is read, worked out and checked before the first DDL statement, because MySQL commits each one:
a check that fails leaves the database untouched. The API must be stopped while this runs, or attendance
written meanwhile would be lost (.github/workflows/deploy.yml stops it).

What changes on purpose: a member recorded twice for one day of an event is paid once. ``attendance.copy``
grants are deleted with the feature. A downgrade brings neither back.

Revision ID: b9c0d1e2f3a4
Revises: f6a7b8c9d020
Create Date: 2026-12-23 23:30:00.000000
"""

import json
import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, NamedTuple, Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

from app.DB.ids import new_id

logger = logging.getLogger("alembic.runtime.migration")

revision: str = "b9c0d1e2f3a4"
down_revision: Union[str, Sequence[str], None] = "f6a7b8c9d020"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_CHAR = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
ID = mysql.INTEGER(unsigned=True)

ONE_DAY = timedelta(days=1)
# Attendance written before 06:00 was read as the day before (config.ATTENDANCE_EARLY_HOURS_THRESHOLD).
EARLY_HOURS = timedelta(hours=6)
# "Organized a ..." actions in production (docs/HARDCODED_ACTION_IDS.md). Their action_type is "composite",
# which attendance actions share, so an unused one can only be told apart by its id.
DEPARTMENT_ACTION_IDS = {51, 52, 53, 54, 86, 88, 90, 105}

event_days = sa.table("event_days", *(sa.column(name) for name in ("id", "event_id", "starts_at", "ends_at")))
event_points = sa.table(
    "event_points", *(sa.column(name) for name in ("event_id", "recipient", "action_id", "base_points", "adjustment"))
)
attendances = sa.table("attendances", *(sa.column(name) for name in ("id", "event_day_id", "member_id", "recorded_at")))


class Plan(NamedTuple):
    days: list[dict[str, Any]]
    points: list[dict[str, Any]]
    attendances: list[dict[str, Any]]
    departments: dict[int, int]  # event: the department that runs it
    day_ids: dict[tuple[int, str], str]  # (event, ISO date): day


def _rows(sql: str, **params) -> list[Any]:
    return list(op.get_bind().execute(sa.text(sql), params))


def _days_of(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """One day every 24 hours from the start, as attendance has always counted them (app/DB/event_days.py from_span)."""
    if end < start:
        end = datetime.combine(start.date(), end.time())
        end = end + ONE_DAY if end < start else start
    count = (end - start).days + 1
    last = end - (count - 1) * ONE_DAY
    return [(start + i * ONE_DAY, last + i * ONE_DAY) for i in range(count)]


# ---------------------------------------------------------------- upgrade: plan and checks, no DDL


def _plan() -> Plan:
    problems: list[str] = []
    events = {row.id: row for row in _rows("SELECT id, start_datetime AS start, end_datetime AS end FROM events")}

    days: list[dict[str, Any]] = []
    days_of: dict[int, list[dict[str, Any]]] = {}
    for event_id, event in events.items():
        days_of[event_id] = [
            {"id": new_id(), "event_id": event_id, "starts_at": starts, "ends_at": ends}
            for starts, ends in _days_of(event.start, event.end)
        ]
        days += days_of[event_id]
    day_ids = {(day["event_id"], day["starts_at"].date().isoformat()): day["id"] for day in days}

    # What a day pays, and which department runs the event.
    adjustments = {
        row.log_id: int(row.value)
        for row in _rows(
            "SELECT log_id, SUM(IF(type = 'discount', -CAST(value AS SIGNED), CAST(value AS SIGNED))) AS value "
            "FROM modifications GROUP BY log_id"
        )
    }
    department_rows: dict[int, list[int]] = defaultdict(list)
    for row in _rows("SELECT log_id, department_id FROM departments_logs"):
        department_rows[row.log_id].append(row.department_id)
    member_rows: dict[int, list[Any]] = defaultdict(list)
    for row in _rows("SELECT id, log_id, member_id, date FROM members_logs ORDER BY date, id"):
        member_rows[row.log_id].append(row)

    points: dict[tuple[int, str], dict[str, Any]] = {}
    attendance_log: dict[int, int] = {}
    departments: dict[int, int] = {}
    old_department_points: Counter[int] = Counter()
    logs = _rows(
        "SELECT l.id, l.event_id, l.action_id, l.points, a.action_type FROM logs l JOIN actions a ON a.id = l.action_id"
    )
    for log in logs:
        members, owners = member_rows.get(log.id), department_rows.get(log.id)
        if log.event_id is None:
            if members or owners:
                problems.append(f"log {log.id} has attendance or a department, and no event")
            continue
        if members and owners:
            problems.append(f"log {log.id} (event {log.event_id}) has both attendance and a department")
            continue
        is_department = not members and (
            bool(owners) or log.action_type == "department" or log.action_id in DEPARTMENT_ACTION_IDS
        )
        key = (log.event_id, "department" if is_department else "attendee")
        if key in points:
            problems.append(f"event {log.event_id} has two {key[1]} logs")
            continue
        points[key] = {
            "event_id": log.event_id,
            "recipient": key[1],
            "action_id": log.action_id,
            "base_points": log.points,
            "adjustment": adjustments.get(log.id, 0),
        }
        if not is_department:
            attendance_log[log.event_id] = log.id
        if owners:
            if len(set(owners)) > 1:
                problems.append(f"event {log.event_id} is run by more than one department")
            departments[log.event_id] = owners[0]
            old_department_points[log.event_id] = len(owners) * (log.points + adjustments.get(log.id, 0))

    # A department is paid for every day of its event.
    for event_id in departments:
        row = points.get((event_id, "department"))
        new = len(days_of[event_id]) * (row["base_points"] + row["adjustment"]) if row else 0
        if new != old_department_points[event_id]:
            problems.append(f"event {event_id}: its department has {old_department_points[event_id]} points, not {new}")

    # Attendance: each row's day, then a free day for the rows whose time is outside the event.
    planned: list[dict[str, Any]] = []
    dropped = dropped_points = 0
    for event_id, log_id in attendance_log.items():
        event, event_member_rows = events[event_id], member_rows.get(log_id, [])
        old_days = max((event.end - event.start).days + 1, 0)
        taken: dict[int, set[str]] = defaultdict(set)
        outside = []
        at_time = Counter(row.date for row in event_member_rows if row.date.second == 0)

        def attend(row: Any, day_id: str) -> None:
            taken[row.member_id].add(day_id)
            # Staff marking by hand stored the event's start time: it says which day, not when it was written.
            # A start that was edited since shows as several members on the same whole minute.
            known = row.date.time() != event.start.time() and at_time[row.date] < 3
            planned.append(
                {
                    "id": new_id(),
                    "event_day_id": day_id,
                    "member_id": row.member_id,
                    "recorded_at": row.date if known else None,
                }
            )

        for row in event_member_rows:
            at_start = row.date.time() == event.start.time()
            day_id = day_ids.get((event_id, (row.date if at_start else row.date - EARLY_HOURS).date().isoformat()))
            if day_id is None:
                outside.append(row)
            elif day_id not in taken[row.member_id]:
                attend(row, day_id)
        for row in outside:
            free = next((day["id"] for day in days_of[event_id] if day["id"] not in taken[row.member_id]), None)
            if free is not None:
                attend(row, free)

        pays = points[event_id, "attendee"]
        for member_id, before in Counter(row.member_id for row in event_member_rows).items():
            after = len(taken[member_id])
            if after == 0:
                problems.append(f"event {event_id}: a member loses their attendance")
            if before == old_days and after != len(days_of[event_id]):
                problems.append(f"event {event_id}: a member loses their certificate")
            dropped += before - after
            dropped_points += (before - after) * (pays["base_points"] + pays["adjustment"])

    if problems:
        raise RuntimeError("Nothing was changed. Fix these first:\n" + "\n".join(problems))
    logger.info(
        "%d days, %d prices, %d attendances; %d repeated attendances dropped (%d points)",
        len(days),
        len(points),
        len(planned),
        dropped,
        dropped_points,
    )
    return Plan(days, list(points.values()), planned, departments, day_ids)


# ---------------------------------------------------------------- upgrade: write


def _create_tables() -> None:
    op.create_table(
        "event_days",
        sa.Column("id", UUID_CHAR, primary_key=True),
        sa.Column("event_id", ID, nullable=False),
        sa.Column("starts_at", sa.DateTime(), nullable=False),
        sa.Column("ends_at", sa.DateTime(), nullable=False),
        sa.Column("date", sa.Date(), sa.Computed("CAST(starts_at AS DATE)", persisted=True), nullable=False),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_event_days_event", ondelete="CASCADE"),
        sa.UniqueConstraint("event_id", "date", name="uq_event_days_event_date"),
        sa.CheckConstraint("ends_at >= starts_at", name="ck_event_days_ends_after_start"),
        sa.Index("ix_event_days_starts_at", "starts_at"),
    )
    op.create_table(
        "event_points",
        sa.Column("event_id", ID, primary_key=True, autoincrement=False),
        sa.Column("recipient", sa.Enum("attendee", "department"), primary_key=True),
        sa.Column("action_id", ID, nullable=False),
        sa.Column("base_points", mysql.INTEGER(), nullable=False),
        sa.Column("adjustment", mysql.INTEGER(), nullable=False, server_default=sa.text("'0'")),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_event_points_event", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["action_id"], ["actions.id"], name="fk_event_points_action", ondelete="RESTRICT"),
        sa.Index("fk_event_points_action", "action_id"),
    )
    op.create_table(
        "attendances",
        sa.Column("id", UUID_CHAR, primary_key=True),
        sa.Column("event_day_id", UUID_CHAR, nullable=False),
        sa.Column("member_id", ID, nullable=False),
        sa.Column("method", sa.Enum("qr", "card", "manual", "import"), nullable=True),
        sa.Column("recorded_at", sa.DateTime(), nullable=True),
        sa.Column("recorded_by", ID, nullable=True),
        sa.ForeignKeyConstraint(
            ["event_day_id"], ["event_days.id"], name="fk_attendances_event_day", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_attendances_member"),
        sa.ForeignKeyConstraint(
            ["recorded_by"], ["members.id"], name="fk_attendances_recorded_by", ondelete="SET NULL"
        ),
        sa.UniqueConstraint("event_day_id", "member_id", name="uq_attendances_day_member"),
        sa.Index("fk_attendances_member", "member_id"),
        sa.Index("fk_attendances_recorded_by", "recorded_by"),
    )
    op.add_column("events", sa.Column("department_id", ID, nullable=True))
    op.create_index("fk_events_department", "events", ["department_id"])
    op.create_foreign_key(
        "fk_events_department", "events", "departments", ["department_id"], ["id"], ondelete="RESTRICT"
    )


def _drop_new() -> None:
    for table in ("attendances", "event_points", "event_days"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("events")}
    if "department_id" in columns:
        keys = {key["name"] for key in sa.inspect(op.get_bind()).get_foreign_keys("events")}
        if "fk_events_department" in keys:
            op.drop_constraint("fk_events_department", "events", type_="foreignkey")
        op.drop_column("events", "department_id")


def _fill(plan: Plan) -> None:
    bind = op.get_bind()
    for table, rows in ((event_days, plan.days), (event_points, plan.points), (attendances, plan.attendances)):
        if rows:
            bind.execute(sa.insert(table), rows)
        stored = bind.scalar(sa.select(sa.func.count()).select_from(table))
        if stored != len(rows):
            raise RuntimeError(f"{table.name} has {stored} rows, not {len(rows)}")
    if plan.departments:
        bind.execute(
            sa.text("UPDATE events SET department_id = :department WHERE id = :event"),
            [{"event": event, "department": department} for event, department in plan.departments.items()],
        )


def _move_push_causes(day_ids: dict[tuple[int, str], str]) -> None:
    """A points push names the attendance it is about: by day now, not by log and date."""
    updates = []
    for row in _rows(
        "SELECT id, member_id, event_id, payload FROM push_notifications "
        "WHERE kind = 'points' AND JSON_UNQUOTE(JSON_EXTRACT(payload, '$.cause.type')) = 'attendance'"
    ):
        payload = json.loads(row.payload) if isinstance(row.payload, str) else row.payload
        day_id = day_ids.get((row.event_id, payload["cause"].get("day")))
        if day_id is None:
            continue  # About a day the event no longer has: delivery drops it if it was never sent.
        payload["cause"] = {"type": "attendance", "event_day_id": day_id}
        updates.append({"id": row.id, "payload": json.dumps(payload), "key": f"points:day:{day_id}:{row.member_id}"})
    if updates:
        op.get_bind().execute(
            sa.text("UPDATE IGNORE push_notifications SET payload = :payload, dedupe_key = :key WHERE id = :id"),
            updates,
        )


def _open_events_view(start: str, end: str) -> None:
    op.execute("DROP VIEW IF EXISTS open_events")
    op.execute(f"""
        CREATE VIEW open_events AS
        SELECT
            e.id AS id,
            e.name AS name,
            e.description AS description,
            e.location_type AS location_type,
            e.location AS location,
            {start} AS start_datetime,
            {end} AS end_datetime,
            e.status AS status,
            e.level AS level,
            e.image_url AS image_url,
            e.meeting_url AS meeting_url,
            e.meeting_url_visibility AS meeting_url_visibility,
            e.is_official AS is_official,
            e.semester_id AS semester_id,
            e.created_at AS created_at,
            e.published_at AS published_at,
            e.cancelled_at AS cancelled_at,
            f.id AS form_id,
            f.form_type AS form_type,
            f.google_responders_url AS google_responders_url,
            f.registration_status AS registration_status
        FROM events e
        JOIN forms f ON f.event_id = e.id
        WHERE e.status = 'published'
    """)


def _copy() -> None:
    """Everything up to the first drop. The old tables are untouched, so it can start over."""
    plan = _plan()
    _drop_new()
    try:
        _create_tables()
        _fill(plan)
    except Exception:
        # The old release starts again after this, and reads the view.
        _drop_new()
        _open_events_view("e.start_datetime", "e.end_datetime")
        raise

    _open_events_view(
        "(SELECT MIN(d.starts_at) FROM event_days d WHERE d.event_id = e.id)",
        "(SELECT MAX(d.ends_at) FROM event_days d WHERE d.event_id = e.id)",
    )
    _move_push_causes(plan.day_ids)
    for table in ("shared_permissions", "department_permissions", "permission_grants"):
        op.execute(f"DELETE FROM {table} WHERE permission = 'attendance.copy'")


def _drop_old() -> None:
    """MySQL commits each statement on its own: this skips what an interrupted run already dropped."""
    for table in ("modifications", "members_logs", "departments_logs", "logs"):
        op.execute(f"DROP TABLE IF EXISTS {table}")
    inspector = sa.inspect(op.get_bind())
    indexes = {index["name"] for index in inspector.get_indexes("events")}
    if "ix_events_semester" not in indexes:
        op.create_index("ix_events_semester", "events", ["semester_id"])
    if "ix_events_semester_start" in indexes:
        op.drop_index("ix_events_semester_start", table_name="events")
    for table, names in (("events", ("start_datetime", "end_datetime")), ("actions", ("is_attendable",))):
        columns = {column["name"] for column in inspector.get_columns(table)}
        for name in names:
            if name in columns:
                op.drop_column(table, name)


def upgrade() -> None:
    # `modifications` is the first table dropped: without it, an earlier run already copied everything.
    if sa.inspect(op.get_bind()).has_table("modifications"):
        _copy()
    _drop_old()


# ---------------------------------------------------------------- downgrade


def _create_old_tables() -> None:
    op.create_table(
        "logs",
        sa.Column("id", ID, primary_key=True, autoincrement=True),
        sa.Column("action_id", ID, nullable=False),
        sa.Column("event_id", ID, nullable=True),
        sa.Column("points", mysql.INTEGER(), nullable=False),
        sa.ForeignKeyConstraint(
            ["action_id"], ["actions.id"], name="logs_ibfk_1", ondelete="CASCADE", onupdate="CASCADE"
        ),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_events", ondelete="CASCADE"),
        sa.Index("action_id", "action_id"),
        sa.Index("fk_events", "event_id"),
    )
    op.create_table(
        "modifications",
        sa.Column("id", ID, primary_key=True, autoincrement=True),
        sa.Column("log_id", ID, nullable=False),
        sa.Column("type", sa.Enum("bonus", "discount"), nullable=False),
        sa.Column("value", ID, nullable=False),
        sa.ForeignKeyConstraint(
            ["log_id"], ["logs.id"], name="modifications_ibfk_1", ondelete="CASCADE", onupdate="CASCADE"
        ),
        sa.Index("log_id", "log_id"),
    )
    op.create_table(
        "departments_logs",
        sa.Column("id", ID, primary_key=True, autoincrement=True),
        sa.Column("department_id", ID, nullable=False),
        sa.Column("log_id", ID, nullable=False),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name="departments_logs_departments_FK",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["log_id"], ["logs.id"], name="departments_logs_logs_FK", ondelete="CASCADE", onupdate="CASCADE"
        ),
        sa.Index("departments_logs_departments_FK", "department_id"),
        sa.Index("departments_logs_idx", "log_id", "department_id"),
    )
    op.create_table(
        "members_logs",
        sa.Column("id", ID, primary_key=True, autoincrement=True),
        sa.Column("member_id", ID, nullable=False),
        sa.Column("log_id", ID, nullable=False),
        sa.Column("date", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.ForeignKeyConstraint(
            ["log_id"], ["logs.id"], name="members_logs_logs_FK", ondelete="CASCADE", onupdate="CASCADE"
        ),
        sa.ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_members_id"),
        sa.Index("fk_members_id", "member_id"),
        sa.Index("idx_members_logs_log_id", "log_id"),
        sa.Index("unique_member_log_day", "member_id", "log_id", "date", unique=True),
    )


def downgrade() -> None:
    """Rebuild the old tables. An event on separate days becomes the whole span between them."""
    op.add_column("actions", sa.Column("is_attendable", mysql.TINYINT(1), nullable=False, server_default="0"))
    # Nothing reads it but the attendance lookup, which needs it on every action attendance was recorded for.
    op.execute(
        "UPDATE actions SET is_attendable = 1 WHERE id IN (76, 77, 78, 79, 87, 89, 108) "
        "OR (id <> 91 AND id IN (SELECT action_id FROM event_points WHERE recipient = 'attendee'))"
    )
    for name in ("start_datetime", "end_datetime"):
        op.add_column(
            "events", sa.Column(name, sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"))
        )
    op.execute("""
        UPDATE events e
        JOIN (SELECT event_id, MIN(starts_at) AS starts, MAX(ends_at) AS ends FROM event_days GROUP BY event_id) d
            ON d.event_id = e.id
        SET e.start_datetime = d.starts, e.end_datetime = d.ends
    """)
    op.create_index("ix_events_semester_start", "events", ["semester_id", "start_datetime"])
    op.drop_index("ix_events_semester", table_name="events")
    _open_events_view("e.start_datetime", "e.end_datetime")

    _create_old_tables()
    op.execute(
        "INSERT INTO logs (action_id, event_id, points) "
        "SELECT action_id, event_id, base_points FROM event_points ORDER BY event_id, recipient DESC"
    )
    # event_points has one row per event and recipient, inserted in that order: number both sides the same way.
    op.execute("""
        CREATE TEMPORARY TABLE log_of AS
        SELECT l.id AS log_id, p.event_id, p.recipient, p.adjustment
        FROM (SELECT id, ROW_NUMBER() OVER (ORDER BY id) AS n FROM logs) l
        JOIN (
            SELECT event_id, recipient, adjustment, ROW_NUMBER() OVER (ORDER BY event_id, recipient DESC) AS n
            FROM event_points
        ) p ON p.n = l.n
    """)
    op.execute("""
        INSERT INTO modifications (log_id, type, value)
        SELECT log_id, IF(adjustment < 0, 'discount', 'bonus'), ABS(adjustment) FROM log_of WHERE adjustment <> 0
    """)
    op.execute("""
        INSERT INTO departments_logs (department_id, log_id)
        SELECT e.department_id, l.log_id
        FROM event_days d
        JOIN events e ON e.id = d.event_id
        JOIN log_of l ON l.event_id = e.id AND l.recipient = 'department'
        WHERE e.department_id IS NOT NULL
    """)
    # The real time when the old code would read the right day from it, the day at the event's start otherwise.
    op.execute("""
        INSERT INTO members_logs (member_id, log_id, date)
        SELECT a.member_id, l.log_id,
            IF(a.recorded_at IS NOT NULL AND DATE(a.recorded_at - INTERVAL 6 HOUR) = d.date,
               a.recorded_at, TIMESTAMP(d.date, TIME(e.start_datetime)))
        FROM attendances a
        JOIN event_days d ON d.id = a.event_day_id
        JOIN events e ON e.id = d.event_id
        JOIN log_of l ON l.event_id = e.id AND l.recipient = 'attendee'
    """)
    attended = op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM attendances"))
    rebuilt = op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM members_logs"))
    if attended != rebuilt:
        raise RuntimeError(f"{attended} attendances became {rebuilt} members_logs rows; the new tables are still there")
    op.execute("""
        UPDATE IGNORE push_notifications p
        JOIN event_days d ON d.id = JSON_UNQUOTE(JSON_EXTRACT(p.payload, '$.cause.event_day_id'))
        JOIN log_of l ON l.event_id = d.event_id AND l.recipient = 'attendee'
        SET p.payload = JSON_SET(p.payload, '$.cause',
                JSON_OBJECT('type', 'attendance', 'log_id', l.log_id, 'day', DATE_FORMAT(d.date, '%Y-%m-%d'))),
            p.dedupe_key = CONCAT('points:', l.log_id, ':', p.member_id, ':', DATE_FORMAT(d.date, '%Y-%m-%d'))
        WHERE p.kind = 'points'
    """)
    op.execute("DROP TEMPORARY TABLE log_of")
    _drop_new()

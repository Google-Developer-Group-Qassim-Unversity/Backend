"""b9c0d1e2f3a4: logs and their dates become event days, attendances and what a day pays."""

import json

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.DB.main import _build_connect_args
from tests.conftest import _drill_server_root

BEFORE = "f6a7b8c9d020"
AFTER = "b9c0d1e2f3a4"

MEMBERS = "(1, 'A', 'A', 'Male'), (2, 'B', 'B', 'Male'), (3, 'C', 'C', 'Female')"
EVENTS = """
    (10, 'Evenings', '2026-07-01 18:00:00', '2026-07-03 21:00:00'),
    (11, 'Past midnight', '2026-07-05 20:00:00', '2026-07-06 01:00:00'),
    (12, 'End before start', '2026-07-07 22:00:00', '2026-07-07 01:00:00'),
    (13, 'Never attended', '2026-07-09 10:00:00', '2026-07-09 12:00:00')
"""
LOGS = """
    (100, 51, 10, 10), (101, 76, 10, 6),
    (102, 51, 11, 10), (103, 76, 11, 6),
    (104, 51, 12, 10), (105, 91, 12, 0),
    (106, 51, 13, 10)
"""
MEMBERS_LOGS = """
    (1, 101, '2026-07-01 18:20:00'), (1, 101, '2026-07-02 18:00:00'), (1, 101, '2026-07-04 01:30:00'),
    (2, 101, '2026-07-02 19:00:00'), (2, 101, '2026-07-03 00:10:00'), (3, 101, '2026-07-20 12:00:00'),
    (1, 103, '2026-07-05 21:00:00'), (1, 103, '2026-07-06 00:30:00'),
    (2, 103, '2026-08-01 12:00:00'),
    (3, 105, '2026-07-07 22:30:00')
"""


@pytest.fixture
def before(downgrade_drill_database_url, monkeypatch):
    """(alembic config, engine) of a scratch database at the revision before, with one of every old shape."""
    root_url = _drill_server_root["server_url"]
    scratch = "gdg_event_days_migration_drill"
    with create_engine(root_url, connect_args=_build_connect_args(root_url)).begin() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS `{scratch}`"))
        conn.execute(text(f"CREATE DATABASE `{scratch}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"))
    url = make_url(root_url).set(database=scratch).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, BEFORE)
    engine = create_engine(url, connect_args=_build_connect_args(url))
    with engine.begin() as conn:
        semester = conn.scalar(text("SELECT id FROM semesters ORDER BY start_date LIMIT 1"))
        for statement in (
            f"INSERT INTO members (id, name, public_name, gender) VALUES {MEMBERS}",
            "INSERT INTO departments (id, name, type, ar_name) VALUES (91, 'Tech', 'practical', 'التقنية')",
            "INSERT INTO actions (id, action_name, points, action_type, ar_action_name, is_attendable) VALUES "
            "(51, 'Organized', 99, 'composite', 'تنظيم', 0), (76, 'Attended', 99, 'member', 'حضور', 1), "
            "(91, 'Space', 0, 'composite', 'مساحة', 0)",
            f"INSERT INTO logs (id, action_id, event_id, points) VALUES {LOGS}",
            "INSERT INTO modifications (log_id, type, value) VALUES (101, 'bonus', 3), (101, 'discount', 1), "
            "(102, 'discount', 4)",
            "INSERT INTO departments_logs (department_id, log_id) VALUES (91, 100), (91, 100), (91, 100), (91, 102), "
            "(91, 104)",
            f"INSERT INTO members_logs (member_id, log_id, date) VALUES {MEMBERS_LOGS}",
            "INSERT INTO shared_permissions (permission) VALUES ('attendance.copy')",
            "INSERT INTO push_notifications (id, member_id, kind, dedupe_key, event_id, payload, status, not_before, "
            "expires_at) VALUES ('00000000-0000-7000-8000-000000000001', 1, 'points', 'points:101:1:2026-07-02', 10, "
            """'{"cause": {"type": "attendance", "log_id": 101, "day": "2026-07-02"}}', 'pending', """
            "'2026-07-02 18:00:00', '2026-07-09 18:00:00')",
        ):
            if statement.startswith("INSERT INTO logs"):
                for row in EVENTS.strip().split("),"):
                    event = row.strip().strip("(),")
                    conn.execute(
                        text(
                            "INSERT INTO events (id, name, start_datetime, end_datetime, location_type, location, status, "
                            f"semester_id) VALUES ({event}, 'on-site', 'Hall', 'published', :semester)".replace(
                                ":0", r"\:0"
                            )
                        ),
                        {"semester": semester},
                    )
            conn.exec_driver_sql(statement)
    yield config, engine
    engine.dispose()


def attended(conn) -> list[tuple]:
    return [
        tuple(row)
        for row in conn.execute(
            text(
                "SELECT d.event_id, a.member_id, CAST(d.date AS CHAR), CAST(a.recorded_at AS CHAR) FROM attendances a "
                "JOIN event_days d ON d.id = a.event_day_id ORDER BY 1, 2, 3"
            )
        )
    ]


def test_every_old_shape_moves_and_comes_back(before):
    config, engine = before
    command.upgrade(config, AFTER)
    with engine.connect() as conn:
        days = conn.execute(
            text("SELECT event_id, CAST(starts_at AS CHAR), CAST(ends_at AS CHAR) FROM event_days ORDER BY 1, 2")
        ).all()
        assert [tuple(day) for day in days] == [
            (10, "2026-07-01 18:00:00", "2026-07-01 21:00:00"),
            (10, "2026-07-02 18:00:00", "2026-07-02 21:00:00"),
            (10, "2026-07-03 18:00:00", "2026-07-03 21:00:00"),
            (11, "2026-07-05 20:00:00", "2026-07-06 01:00:00"),
            (12, "2026-07-07 22:00:00", "2026-07-08 01:00:00"),
            (13, "2026-07-09 10:00:00", "2026-07-09 12:00:00"),
        ]
        assert attended(conn) == [
            (10, 1, "2026-07-01", "2026-07-01 18:20:00"),
            (10, 1, "2026-07-02", None),  # the event's start time: marked by hand, nobody knows when
            (10, 1, "2026-07-03", "2026-07-04 01:30:00"),  # 01:30 is the evening before
            (10, 2, "2026-07-02", "2026-07-02 19:00:00"),  # 00:10 that night was the same day again
            (10, 3, "2026-07-01", "2026-07-20 12:00:00"),  # written long after: the first day free
            (11, 1, "2026-07-05", "2026-07-05 21:00:00"),  # paid twice for one evening, once now
            (11, 2, "2026-07-05", "2026-08-01 12:00:00"),
            (12, 3, "2026-07-07", "2026-07-07 22:30:00"),
        ]
        prices = conn.execute(
            text("SELECT event_id, recipient, action_id, base_points, adjustment FROM event_points ORDER BY 1, 2")
        ).all()
        assert [tuple(row) for row in prices] == [
            (10, "attendee", 76, 6, 2),
            (10, "department", 51, 10, 0),
            (11, "attendee", 76, 6, 0),
            (11, "department", 51, 10, -4),
            (12, "attendee", 91, 0, 0),
            (12, "department", 51, 10, 0),
            (13, "department", 51, 10, 0),
        ]
        assert conn.execute(text("SELECT id, department_id FROM events ORDER BY id")).all() == [
            (10, 91),
            (11, 91),
            (12, 91),
            (13, None),
        ]
        second = conn.scalar(text("SELECT id FROM event_days WHERE event_id = 10 AND date = '2026-07-02'"))
        push = conn.execute(text("SELECT dedupe_key, payload FROM push_notifications")).one()
        assert push.dedupe_key == f"points:day:{second}:1"
        assert json.loads(push.payload)["cause"] == {"type": "attendance", "event_day_id": second}
        assert conn.scalar(text("SELECT COUNT(*) FROM shared_permissions WHERE permission = 'attendance.copy'")) == 0
        assert not {"logs", "members_logs", "departments_logs", "modifications"} & set(inspect(conn).get_table_names())

    command.downgrade(config, BEFORE)
    with engine.connect() as conn:
        spans = conn.execute(
            text("SELECT id, CAST(start_datetime AS CHAR), CAST(end_datetime AS CHAR) FROM events ORDER BY id")
        ).all()
        assert [tuple(row) for row in spans][:2] == [
            (10, "2026-07-01 18:00:00", "2026-07-03 21:00:00"),
            (11, "2026-07-05 20:00:00", "2026-07-06 01:00:00"),
        ]
        rows = conn.execute(
            text(
                "SELECT l.event_id, m.member_id, CAST(m.date AS CHAR), l.points FROM members_logs m "
                "JOIN logs l ON l.id = m.log_id WHERE l.event_id = 10 ORDER BY 2, 3"
            )
        ).all()
        assert [tuple(row) for row in rows] == [
            (10, 1, "2026-07-01 18:20:00", 6),
            (10, 1, "2026-07-02 18:00:00", 6),
            (10, 1, "2026-07-04 01:30:00", 6),
            (10, 2, "2026-07-02 19:00:00", 6),
            (10, 3, "2026-07-01 18:00:00", 6),  # the old code would read the late time as no day of the event
        ]
        departments = conn.execute(
            text(
                "SELECT l.event_id, COUNT(*) FROM departments_logs d JOIN logs l ON l.id = d.log_id GROUP BY 1 ORDER BY 1"
            )
        ).all()
        assert [tuple(row) for row in departments] == [(10, 3), (11, 1), (12, 1)]
        modifications = conn.execute(
            text(
                "SELECT l.event_id, l.action_id, m.type, m.value FROM modifications m "
                "JOIN logs l ON l.id = m.log_id ORDER BY 1"
            )
        ).all()
        assert [tuple(row) for row in modifications] == [(10, 76, "bonus", 2), (11, 51, "discount", 4)]
        push = conn.execute(text("SELECT dedupe_key, payload FROM push_notifications")).one()
        cause = json.loads(push.payload)["cause"]
        assert (cause["type"], cause["day"]) == ("attendance", "2026-07-02")
        assert push.dedupe_key == f"points:{cause['log_id']}:1:2026-07-02"
        assert conn.execute(text("SELECT id FROM actions WHERE is_attendable = 1")).scalars().all() == [76]

    command.upgrade(config, AFTER)  # and forward again, from what the downgrade made
    with engine.connect() as conn:
        assert len(attended(conn)) == 8


@pytest.mark.parametrize(
    "broken, says",
    [
        ("INSERT INTO logs (action_id, event_id, points) VALUES (76, 10, 6)", "event 10 has two attendee logs"),
        ("INSERT INTO departments_logs (department_id, log_id) VALUES (91, 102)", "event 11: its department has"),
        ("INSERT INTO departments_logs (department_id, log_id) VALUES (91, 101)", "both attendance and a department"),
        # Two rows for one evening counted as two of the three days, so this member could take the certificate.
        ("INSERT INTO members_logs (member_id, log_id, date) VALUES (2, 101, '2026-07-01 19:00:00')", "certificate"),
    ],
)
def test_data_it_cannot_carry_stops_it_before_it_changes_anything(before, broken, says):
    config, engine = before
    with engine.begin() as conn:
        conn.exec_driver_sql(broken)
    with pytest.raises(RuntimeError, match=says):
        command.upgrade(config, AFTER)
    with engine.connect() as conn:
        assert "event_days" not in inspect(conn).get_table_names()
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == BEFORE


def test_a_failure_while_filling_leaves_the_old_tables_and_can_run_again(before, monkeypatch):
    from sqlalchemy.dialects.mysql.pymysql import MySQLDialect_pymysql

    config, engine = before
    execute = MySQLDialect_pymysql.do_executemany

    def broken(self, cursor, statement, parameters, context=None):
        if "INSERT INTO attendances" in statement:
            raise RuntimeError("the connection went away")
        return execute(self, cursor, statement, parameters, context)

    with monkeypatch.context() as patched:
        patched.setattr(MySQLDialect_pymysql, "do_executemany", broken)
        with pytest.raises(RuntimeError, match="went away"):
            command.upgrade(config, AFTER)
    with engine.connect() as conn:
        tables = set(inspect(conn).get_table_names())
        assert "members_logs" in tables and not {"event_days", "attendances", "event_points"} & tables
        assert "department_id" not in {column["name"] for column in inspect(conn).get_columns("events")}
    command.upgrade(config, AFTER)
    with engine.connect() as conn:
        assert len(attended(conn)) == 8


def test_an_interrupted_run_is_finished_by_the_next_one(before, monkeypatch):
    from sqlalchemy.dialects.mysql.pymysql import MySQLDialect_pymysql

    config, engine = before
    execute = MySQLDialect_pymysql.do_execute
    # Before anything was dropped, then halfway through dropping.
    for stops_at in ("DROP TABLE IF EXISTS modifications", "DROP COLUMN end_datetime"):

        def broken(self, cursor, statement, parameters, context=None, stops_at=stops_at):
            if stops_at in statement:
                raise RuntimeError("the connection went away")
            return execute(self, cursor, statement, parameters, context)

        with monkeypatch.context() as patched:
            patched.setattr(MySQLDialect_pymysql, "do_execute", broken)
            patched.setattr(MySQLDialect_pymysql, "do_execute_no_params", lambda s, c, q, x=None: broken(s, c, q, None))
            with pytest.raises(RuntimeError, match="went away"):
                command.upgrade(config, AFTER)
    command.upgrade(config, AFTER)
    with engine.connect() as conn:
        assert len(attended(conn)) == 8
        assert not {"logs", "members_logs"} & set(inspect(conn).get_table_names())
        assert not {"start_datetime", "end_datetime"} & {c["name"] for c in inspect(conn).get_columns("events")}
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == AFTER


def test_hand_marks_from_before_the_start_was_edited_have_no_time(before):
    config, engine = before
    with engine.begin() as conn:
        # Marked at the 18:00 the event used to start at; it starts at 20:00 now.
        conn.exec_driver_sql("DELETE FROM members_logs WHERE log_id = 103")
        conn.exec_driver_sql(
            "INSERT INTO members_logs (member_id, log_id, date) VALUES "
            "(1, 103, '2026-07-05 18:00:00'), (2, 103, '2026-07-05 18:00:00'), (3, 103, '2026-07-05 18:00:00')"
        )
    command.upgrade(config, AFTER)
    with engine.connect() as conn:
        assert [row for row in attended(conn) if row[0] == 11] == [(11, m, "2026-07-05", None) for m in (1, 2, 3)]

"""Migration d2e3f4a5b6c8: every booking keeps the days it meant, and an event on separate days frees the rest."""

import json
from datetime import date, datetime

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url

from app.DB.main import _build_connect_args
from tests.conftest import _drill_server_root

BEFORE, AFTER = "c1d2e3f4a5b7", "d2e3f4a5b6c8"
THEN = datetime(2026, 7, 1, 9)
RANGE, UNDATED, GAPPED, MOVED, LATE = (f"0190b000-0000-7000-8000-00000000000{n}" for n in range(1, 6))


@pytest.fixture
def scratch(downgrade_drill_database_url, monkeypatch):
    """A database of its own at the revision before, and the Alembic config that moves it."""
    root_url = _drill_server_root["server_url"]
    name = "gdg_booking_days_drill"
    with create_engine(root_url, connect_args=_build_connect_args(root_url)).begin() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS `{name}`"))
        conn.execute(text(f"CREATE DATABASE `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"))
    url = make_url(root_url).set(database=name).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, BEFORE)
    engine = create_engine(url, connect_args=_build_connect_args(url))
    yield engine, config
    engine.dispose()


def seed(conn) -> None:
    semester = conn.execute(text("SELECT id FROM semesters ORDER BY start_date LIMIT 1")).scalar_one()
    conn.execute(text("INSERT INTO members (id, name, public_name, gender) VALUES (91, 'Ali', 'Ali', 'Male')"))
    conn.execute(text("INSERT INTO departments (id, name, type, ar_name) VALUES (91, 'Tech', 'practical', 'التقنية')"))
    for event_id, days in ((71, (5, 8)), (72, (12, 14))):
        conn.execute(
            text(
                "INSERT INTO events (id, name, location_type, location, status, semester_id) "
                "VALUES (:id, 'Workshop', 'on-site', 'Hall', 'published', :semester)"
            ),
            {"id": event_id, "semester": semester},
        )
        for day in days:
            conn.execute(
                text(
                    "INSERT INTO event_days (id, event_id, starts_at, ends_at) VALUES (UUID(), :event, :starts, :ends)"
                ),
                {"event": event_id, "starts": datetime(2026, 7, day, 18), "ends": datetime(2026, 7, day, 21)},
            )
    gap_modes = {"2026-07-05": "on_site", "2026-07-06": "on_site", "2026-07-07": "on_site", "2026-07-08": "online"}
    for request_id, stage, first, last, event_id, modes in (
        (RANGE, "draft", "2026-07-20", "2026-07-22", None, None),
        (UNDATED, "draft", None, None, None, None),
        (GAPPED, "published", "2026-07-05", "2026-07-08", 71, gap_modes),
        # Its event is on other days than it holds: not this migration's to settle.
        (MOVED, "published", "2026-07-12", "2026-07-13", 72, None),
    ):
        conn.execute(
            text(
                "INSERT INTO event_requests "
                "(id, department_id, requested_by, stage, start_date, end_date, event_id, day_modes, updated_at) "
                "VALUES (:id, 91, 91, :stage, :first, :last, :event, :modes, :then)"
            ),
            {
                "id": request_id,
                "stage": stage,
                "first": first,
                "last": last,
                "event": event_id,
                "modes": json.dumps(modes) if modes else None,
                "then": THEN,
            },
        )
    confirmed = {"start_date": "2026-07-05", "end_date": "2026-07-08", "day_modes": gap_modes, "venue": "Hall"}
    conn.execute(
        text(
            "INSERT INTO event_request_tasks (id, request_id, team, status, deliverable) "
            "VALUES (UUID(), :id, 'logistics', 'done', :deliverable)"
        ),
        {"id": GAPPED, "deliverable": json.dumps(confirmed)},
    )
    conn.execute(
        text(
            "INSERT INTO booking_exceptions (id, department_id, start_date, end_date, reason, requested_by, requested_at) "
            "VALUES (:id, 91, '2026-07-02', '2026-07-03', 'late', 91, :then)"
        ),
        {"id": LATE, "then": THEN},
    )


def test_every_booking_keeps_its_days(scratch):
    engine, config = scratch
    with engine.begin() as conn:
        seed(conn)
    command.upgrade(config, AFTER)

    with engine.begin() as conn:
        rows = conn.execute(text("SELECT id, dates, start_date, end_date, day_modes, updated_at FROM event_requests"))
        requests = {row.id: row for row in rows}
        dates = {key: json.loads(row.dates) if row.dates else None for key, row in requests.items()}
        assert dates == {
            RANGE: ["2026-07-20", "2026-07-21", "2026-07-22"],
            UNDATED: None,
            GAPPED: ["2026-07-05", "2026-07-08"],
            MOVED: ["2026-07-12", "2026-07-13"],
        }
        assert {(row.start_date, row.end_date) for row in requests.values()} == {
            (date(2026, 7, 20), date(2026, 7, 22)),
            (None, None),
            (date(2026, 7, 5), date(2026, 7, 8)),
            (date(2026, 7, 12), date(2026, 7, 13)),
        }
        assert {row.updated_at for row in requests.values()} == {THEN}
        modes = {"2026-07-05": "on_site", "2026-07-08": "online"}
        assert json.loads(requests[GAPPED].day_modes) == modes
        confirmed = json.loads(conn.execute(text("SELECT deliverable FROM event_request_tasks")).scalar_one())
        assert (confirmed["dates"], confirmed["day_modes"], confirmed["venue"]) == (dates[GAPPED], modes, "Hall")
        late = json.loads(conn.execute(text("SELECT dates FROM booking_exceptions")).scalar_one())
        assert late == ["2026-07-02", "2026-07-03"]

    command.downgrade(config, BEFORE)
    with engine.begin() as conn:
        back = conn.execute(
            text("SELECT start_date, end_date FROM event_requests WHERE id = :id"), {"id": GAPPED}
        ).one()
        assert tuple(back) == (date(2026, 7, 5), date(2026, 7, 8))
        assert conn.execute(text("SELECT start_date FROM booking_exceptions")).scalar_one() == date(2026, 7, 2)
    command.upgrade(config, AFTER)


def test_a_row_with_half_a_range_stops_it(scratch):
    engine, config = scratch
    with engine.begin() as conn:
        seed(conn)
        conn.execute(text("UPDATE event_requests SET end_date = NULL WHERE id = :id"), {"id": RANGE})
    with pytest.raises(RuntimeError, match=RANGE):
        command.upgrade(config, AFTER)


def test_an_upgrade_cut_off_halfway_finishes_when_run_again(scratch):
    """The database is reached over the internet and MySQL can't roll a DDL back: the next deploy must pick it up."""
    engine, config = scratch
    with engine.begin() as conn:
        seed(conn)
    cut_at = ""

    def drop_connection(_conn, _cursor, statement, *_):
        if cut_at in " ".join(statement.split()):
            raise ConnectionError("Lost connection to MySQL server during query")

    event.listen(Engine, "before_cursor_execute", drop_connection)
    try:
        for cut_at in (
            "ALTER TABLE event_requests MODIFY",
            "ALTER TABLE booking_exceptions DROP CHECK",
            "ALTER TABLE booking_exceptions DROP COLUMN start_date",
            "ALTER TABLE booking_exceptions DROP COLUMN end_date",
            "UPDATE alembic_version SET version_num='d2e3f4a5b6c8'",
            "CREATE TABLE project_images",
            "UPDATE alembic_version SET version_num='e3f4a5b6c7d9'",
            "UPDATE alembic_version SET version_num='f4a5b6c7d8ea'",
        ):
            with pytest.raises(ConnectionError):
                command.upgrade(config, "f4a5b6c7d8ea")
    finally:
        event.remove(Engine, "before_cursor_execute", drop_connection)
    command.upgrade(config, "f4a5b6c7d8ea")

    with engine.begin() as conn:
        dates = dict(conn.execute(text("SELECT id, dates FROM event_requests WHERE dates IS NOT NULL")).tuples().all())
        assert json.loads(dates[GAPPED]) == ["2026-07-05", "2026-07-08"]
        assert json.loads(dates[RANGE]) == ["2026-07-20", "2026-07-21", "2026-07-22"]
        late = json.loads(conn.execute(text("SELECT dates FROM booking_exceptions")).scalar_one())
        assert late == ["2026-07-02", "2026-07-03"]
        assert conn.execute(text("SELECT name, enabled FROM automatic_emails")).tuples().all() == [
            ("account-expiry", 0)
        ]


def test_days_given_up_between_two_tries_stay_given_up(scratch):
    """The first try filled ``dates`` and was cut off; the old release, running again, then cancelled a request."""
    engine, config = scratch
    with engine.begin() as conn:
        seed(conn)
        conn.execute(text("ALTER TABLE event_requests ADD COLUMN dates JSON"))
        conn.execute(text("UPDATE event_requests SET dates = JSON_ARRAY('2026-07-20') WHERE id = :id"), {"id": RANGE})
        conn.execute(text("UPDATE event_requests SET start_date = NULL, end_date = NULL WHERE id = :id"), {"id": RANGE})
    command.upgrade(config, AFTER)
    with engine.begin() as conn:
        row = conn.execute(text("SELECT dates, start_date FROM event_requests WHERE id = :id"), {"id": RANGE}).one()
        assert tuple(row) == (None, None)

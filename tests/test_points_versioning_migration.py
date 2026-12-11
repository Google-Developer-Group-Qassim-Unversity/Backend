"""Migration test for d4e8a1c7b9f3: logs.points is backfilled so no total changes (GDG-25)."""

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.DB.main import _build_connect_args
from tests.conftest import _drill_server_root
from tests.test_bonuses_migration import _current_totals, _legacy_totals

BEFORE = "a062bbb258d7"
AFTER = "d4e8a1c7b9f3"


def test_points_snapshot_backfill_keeps_every_total(downgrade_drill_database_url, monkeypatch):
    root_url = _drill_server_root["server_url"]
    scratch_db = "gdg_points_versioning_drill"
    root_engine = create_engine(root_url, connect_args=_build_connect_args(root_url))
    with root_engine.begin() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS `{scratch_db}`"))
        conn.execute(text(f"CREATE DATABASE `{scratch_db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"))

    url = make_url(root_url).set(database=scratch_db).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, BEFORE)
    engine = create_engine(url, connect_args=_build_connect_args(url))
    try:
        with engine.begin() as conn:
            sem_id, next_semester = (
                conn.execute(text("SELECT id FROM semesters ORDER BY start_date LIMIT 2")).scalars().all()
            )
            conn.execute(text("INSERT INTO members (id, name, public_name, gender) VALUES (91, 'Ali', 'Ali', 'Male')"))
            conn.execute(
                text("INSERT INTO departments (id, name, type, ar_name) VALUES (91, 'Tech', 'practical', 'التقنية')")
            )
            conn.execute(
                text(
                    "INSERT INTO actions (id, action_name, points, action_type, ar_action_name) VALUES "
                    "(51, 'Organized On-site', 10, 'composite', 'تنظيم حضوري'), "
                    "(76, 'On-site attendance', 6, 'member', 'حضور حضوري'), "
                    "(79, 'Meetup attendance', 3, 'member', 'حضور لقاء')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO events (id, name, location_type, location, start_datetime, end_datetime, status, semester_id) VALUES "
                    "(12, 'Workshop', 'on-site', 'Hall', '2026-07-03 10:00:00', '2026-07-03 12:00:00', 'published', :sem), "
                    "(13, 'Meetup', 'on-site', 'Hall', '2026-09-04 10:00:00', '2026-09-04 12:00:00', 'published', :later)"
                ),
                {"sem": sem_id, "later": next_semester},
            )
            conn.execute(
                text(
                    "INSERT INTO logs (id, action_id, event_id) VALUES "
                    "(100, 51, 12), (101, 76, 12), (102, 79, 13), (103, 51, 13)"
                )
            )
            conn.execute(
                text("INSERT INTO members_logs (member_id, log_id, date) VALUES (91, 101, NOW()), (91, 102, NOW())")
            )
            conn.execute(text("INSERT INTO departments_logs (department_id, log_id) VALUES (91, 100), (91, 103)"))
            conn.execute(
                text("INSERT INTO modifications (log_id, type, value) VALUES (101, 'bonus', 2), (102, 'discount', 2)")
            )
            before = _legacy_totals(conn)
            assert before == {
                ("member", sem_id, 91): 8,
                ("member", next_semester, 91): 1,
                ("department", sem_id, 91): 10,
                ("department", next_semester, 91): 10,
            }

        command.upgrade(config, AFTER)
        with engine.connect() as conn:
            snapshots = {row.id: row.points for row in conn.execute(text("SELECT id, points FROM logs ORDER BY id"))}
            assert snapshots == {100: 10, 101: 6, 102: 3, 103: 10}
            assert _current_totals(conn) == before

        # The point of GDG-25: a rule change after the snapshot moves nothing.
        with engine.begin() as conn:
            conn.execute(text("UPDATE actions SET points = points + 100"))
        with engine.connect() as conn:
            assert _current_totals(conn) == before

        command.downgrade(config, BEFORE)
        assert "points" not in {column["name"] for column in inspect(engine).get_columns("logs")}
        command.upgrade(config, "head")
        command.check(config)
    finally:
        engine.dispose()
        with root_engine.begin() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS `{scratch_db}`"))
        root_engine.dispose()

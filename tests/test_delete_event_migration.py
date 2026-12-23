"""8e6f7a8b9c0d deletes the requests left published after their event was deleted."""

import uuid

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.DB.main import _build_connect_args
from tests.conftest import _drill_server_root

BEFORE = "7d5e6f7a8b9c"
AFTER = "8e6f7a8b9c0d"


def test_requests_published_without_an_event_are_deleted(downgrade_drill_database_url, monkeypatch):
    root_url = _drill_server_root["server_url"]
    scratch_db = "gdg_delete_event_migration_drill"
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
        suffix = uuid.uuid4().hex[:8]
        with engine.begin() as conn:
            conn.execute(
                text("INSERT INTO departments (name, ar_name, type) VALUES (:n, 'قسم', 'practical')"),
                {"n": f"Orphans {suffix}"},
            )
            department_id = conn.execute(text("SELECT LAST_INSERT_ID()")).scalar()
            conn.execute(
                text(
                    "INSERT INTO members (name, email, phone_number, uni_id, gender, uni_level, uni_college) "
                    "VALUES ('Orphans', :e, '0501112233', :u, 'Male', 4, 'Engineering')"
                ),
                {"e": f"{suffix}@example.com", "u": f"orp{suffix}"},
            )
            member_id = conn.execute(text("SELECT LAST_INSERT_ID()")).scalar()

        orphan, draft = str(uuid.uuid4()), str(uuid.uuid4())
        with engine.begin() as conn:
            for request_id, stage in ((orphan, "published"), (draft, "draft")):
                conn.execute(
                    text(
                        "INSERT INTO event_requests (id, department_id, created_by, title, stage, "
                        "start_date, end_date) VALUES (:id, :d, :m, 'Orphan', :stage, '2026-07-20', '2026-07-20')"
                    ),
                    {"id": request_id, "d": department_id, "m": member_id, "stage": stage},
                )
                conn.execute(
                    text(
                        "INSERT INTO event_request_tasks (id, request_id, team, status) VALUES (:t, :r, 'design', 'done')"
                    ),
                    {"t": str(uuid.uuid4()), "r": request_id},
                )

        command.upgrade(config, AFTER)

        with engine.begin() as conn:
            left = conn.execute(text("SELECT id FROM event_requests WHERE department_id = :d"), {"d": department_id})
            assert list(left.scalars()) == [draft]
            tasks = conn.execute(
                text("SELECT request_id FROM event_request_tasks WHERE request_id = :r"), {"r": orphan}
            )
            assert list(tasks.scalars()) == []
    finally:
        engine.dispose()
        with root_engine.begin() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS `{scratch_db}`"))
        root_engine.dispose()

"""7d5e6f7a8b9c turns integer ids into UUIDs: every row and every link between rows must survive it.

Runs in an isolated scratch schema so downgrading past newer revisions never
strips seeded columns on the session database.
"""

import uuid

from alembic import command
from alembic.config import Config
from sqlalchemy import bindparam, create_engine, text
from sqlalchemy.engine import make_url

from app.DB.main import _build_connect_args
from tests.conftest import _drill_server_root

BEFORE = "6c4d5e6f7a8b"
AFTER = "7d5e6f7a8b9c"


def _is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def test_integer_ids_become_uuids_and_every_link_survives(downgrade_drill_database_url, monkeypatch):
    root_url = _drill_server_root["server_url"]
    scratch_db = "gdg_uuid_migration_drill"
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
                {"n": f"Migrated {suffix}"},
            )
            department_id = conn.execute(text("SELECT LAST_INSERT_ID()")).scalar()
            conn.execute(
                text(
                    "INSERT INTO members (name, email, phone_number, uni_id, gender, uni_level, uni_college) "
                    "VALUES ('Migrated', :e, '0501112233', :u, 'Male', 4, 'Engineering')"
                ),
                {"e": f"{suffix}@example.com", "u": f"mig{suffix}"},
            )
            member_id = conn.execute(text("SELECT LAST_INSERT_ID()")).scalar()
            semester_id = conn.execute(text("SELECT id FROM semesters WHERE hijri_code = 475")).scalar()

        with engine.begin() as conn:
            run = lambda sql, **p: conn.execute(text(sql), {"d": department_id, "m": member_id, **p})  # noqa: E731
            run("INSERT INTO event_requests (department_id, created_by, title) VALUES (:d, :m, 'First')")
            first = conn.execute(text("SELECT LAST_INSERT_ID()")).scalar()
            run("INSERT INTO event_requests (department_id, created_by, title) VALUES (:d, :m, 'Second')")
            second = conn.execute(text("SELECT LAST_INSERT_ID()")).scalar()
            for request_id in (first, second):
                run("INSERT INTO event_request_partners (request_id, department_id) VALUES (:r, :d)", r=request_id)
                run(
                    "INSERT INTO event_request_tasks (request_id, team, status) VALUES (:r, 'design', 'open')",
                    r=request_id,
                )
                run(
                    "INSERT INTO pipeline_notifications (department_id, request_id, kind) "
                    "VALUES (:d, :r, 'request_received')",
                    r=request_id,
                )
                notification = conn.execute(text("SELECT LAST_INSERT_ID()")).scalar()
                run(
                    "INSERT INTO pipeline_notification_reads (notification_id, member_id) VALUES (:n, :m)",
                    n=notification,
                )
            run(
                "INSERT INTO pipeline_penalties (request_id, department_id, late_days, points, reason) "
                "VALUES (:r, :d, 2, 2, 'late')",
                r=second,
            )
            run(
                "INSERT INTO permission_grants (semester_id, department_id, member_id, permission, granted_by) "
                "VALUES (:s, :d, :m, 'events.edit', :m)",
                s=semester_id,
            )

        command.upgrade(config, AFTER)

        with engine.connect() as conn:
            rows = conn.execute(
                text("SELECT id, title FROM event_requests WHERE department_id = :d ORDER BY title"),
                {"d": department_id},
            ).all()
            assert [title for _id, title in rows] == ["First", "Second"]
            assert all(_is_uuid(request_id) for request_id, _ in rows)
            by_title = {title: request_id for request_id, title in rows}

            for table in ("event_request_partners", "event_request_tasks", "pipeline_notifications"):
                linked = conn.execute(
                    text(f"SELECT request_id FROM {table} WHERE request_id IN :ids").bindparams(
                        bindparam("ids", expanding=True)
                    ),
                    {"ids": list(by_title.values())},
                ).scalars()
                assert sorted(linked) == sorted(by_title.values()), table
            penalty = conn.execute(
                text("SELECT id, request_id FROM pipeline_penalties WHERE department_id = :d"), {"d": department_id}
            ).one()
            assert _is_uuid(penalty.id) and penalty.request_id == by_title["Second"]

            reads = conn.execute(
                text(
                    "SELECT n.request_id FROM pipeline_notification_reads r "
                    "JOIN pipeline_notifications n ON n.id = r.notification_id WHERE r.member_id = :m"
                ),
                {"m": member_id},
            ).scalars()
            assert sorted(reads) == sorted(by_title.values())

            grant = conn.execute(
                text("SELECT id FROM permission_grants WHERE member_id = :m"), {"m": member_id}
            ).scalar()
            assert _is_uuid(grant)
    finally:
        engine.dispose()
        with root_engine.begin() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS `{scratch_db}`"))
        root_engine.dispose()

"""Migration test for 45a9183e23b0: actions.is_attendable, composite_actions, and dropping points views."""

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url

from app.DB.main import _build_connect_args
from tests.conftest import _drill_server_root

BEFORE = "d4e8a1c7b9f3"
AFTER = "45a9183e23b0"


def test_actions_migration_backfills_flags_skips_missing_pairs_drops_views_and_downgrades(
    downgrade_drill_database_url, monkeypatch, capsys
):
    root_url = _drill_server_root["server_url"]
    scratch_db = "gdg_actions_migration_drill"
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
            # Seed a subset of production action ids so we exercise both present pairs
            # and skipped missing pairs, plus 91 (non-attendable) and 108 (attendable).
            conn.execute(
                text(
                    "INSERT INTO actions (id, action_name, points, action_type, ar_action_name) VALUES "
                    "(51, 'Organized On-site', 30, 'composite', 'تنظيم حضوري'), "
                    "(76, 'On-site attendance', 6, 'member', 'حضور حضوري'), "
                    "(90, 'Organized Twitter Space', 10, 'composite', 'تنظيم مساحة'), "
                    "(91, 'Attend Twitter Space', 0, 'composite', 'حضور مساحة'), "
                    "(105, 'Host Tournament', 20, 'department', 'تنظيم بطولة'), "
                    "(108, 'Tournament participation', 5, 'bonus', 'مشاركة بطولة')"
                )
            )
            views_before = set(inspect(conn).get_view_names())
            assert {
                "members_points",
                "departments_points",
                "departments_points_history",
                "members_points_history",
            } <= views_before

        capsys.readouterr()
        command.upgrade(config, AFTER)
        assert "Skipping composite action pair (52, 77)" in capsys.readouterr().err

        with engine.connect() as conn:
            attendable = {
                row[0]: int(row[1])
                for row in conn.execute(text("SELECT id, is_attendable FROM actions ORDER BY id")).fetchall()
            }
            assert attendable == {51: 0, 76: 1, 90: 0, 91: 0, 105: 0, 108: 1}

            pairs = [
                (int(r[0]), int(r[1]), int(r[2]))
                for r in conn.execute(
                    text(
                        "SELECT department_action_id, member_action_id, `order` FROM composite_actions ORDER BY `order`"
                    )
                ).fetchall()
            ]
            assert pairs == [(51, 76, 0), (90, 91, 6), (105, 108, 7)]

            views_after = set(inspect(conn).get_view_names())
            assert not (
                views_after
                & {
                    "members_points",
                    "departments_points",
                    "departments_points_history",
                    "members_points_history",
                    "member_event_history",
                }
            )
            assert {"forms_submissions", "open_events"} <= views_after

        command.downgrade(config, BEFORE)
        with engine.connect() as conn:
            assert "composite_actions" not in set(inspect(conn).get_table_names())
            action_cols = {c["name"] for c in inspect(conn).get_columns("actions")}
            assert "is_attendable" not in action_cols
            views_restored = set(inspect(conn).get_view_names())
            assert {
                "members_points",
                "departments_points",
                "departments_points_history",
                "members_points_history",
            } <= views_restored

        command.upgrade(config, AFTER)
        command.upgrade(config, "head")
        command.check(config)
    finally:
        engine.dispose()
        with root_engine.begin() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS `{scratch_db}`"))
        root_engine.dispose()

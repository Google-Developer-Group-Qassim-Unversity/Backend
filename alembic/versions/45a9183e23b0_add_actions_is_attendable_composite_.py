"""add actions is_attendable composite_actions and drop points views

Revision ID: 45a9183e23b0
Revises: d4e8a1c7b9f3
Create Date: 2026-12-23 00:05:00.000000

Replaces the two hardcoded production ID lists in code (`ATTENDABLE_ACTION_IDS`
and `COMPOSITE_ACTION_IDS`, see docs/HARDCODED_ACTION_IDS.md) with schema:

- ``actions.is_attendable`` marks which actions can record attendance.
- ``composite_actions`` stores the ordered (department_action_id, member_action_id)
  points tiers offered by GET /actions and the events pipeline.
- Drops the four deprecated SQL points views (``members_points``,
  ``departments_points``, ``departments_points_history``,
  ``members_points_history`` / ``member_event_history``); all points queries
  live in ``app/DB/points.py`` and read snapshotted ``logs.points``.
"""

import logging
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql


revision: str = "45a9183e23b0"
down_revision: Union[str, Sequence[str], None] = "d4e8a1c7b9f3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger(__name__)

# Production action IDs backfilled into schema (docs/HARDCODED_ACTION_IDS.md).
# 91 (attend a twitter space) stays 0: spaces do not mark attendance.
_ATTENDABLE_ACTION_IDS: tuple[int, ...] = (76, 77, 78, 79, 87, 89, 108)

_COMPOSITE_ACTION_PAIRS: tuple[tuple[int, int, int], ...] = (
    (51, 76, 0),
    (52, 77, 1),
    (53, 78, 2),
    (54, 79, 3),
    (86, 87, 4),
    (88, 89, 5),
    (90, 91, 6),
    (105, 108, 7),
)


def upgrade() -> None:
    op.add_column(
        "actions", sa.Column("is_attendable", mysql.TINYINT(1), nullable=False, server_default=sa.text("'0'"))
    )

    op.create_table(
        "composite_actions",
        sa.Column("department_action_id", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("member_action_id", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("order", sa.Integer(), nullable=False, server_default=sa.text("'0'")),
        sa.PrimaryKeyConstraint("department_action_id", "member_action_id"),
        sa.ForeignKeyConstraint(
            ["department_action_id"], ["actions.id"], name="fk_composite_actions_department_action", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["member_action_id"], ["actions.id"], name="fk_composite_actions_member_action", ondelete="RESTRICT"
        ),
    )

    conn = op.get_bind()
    existing_ids = {int(row[0]) for row in conn.execute(sa.text("SELECT id FROM actions")).fetchall()}

    attendable_present = [action_id for action_id in _ATTENDABLE_ACTION_IDS if action_id in existing_ids]
    if attendable_present:
        placeholders = ", ".join(str(action_id) for action_id in attendable_present)
        conn.execute(sa.text(f"UPDATE actions SET is_attendable = 1 WHERE id IN ({placeholders})"))

    for dept_id, member_id, order in _COMPOSITE_ACTION_PAIRS:
        if dept_id in existing_ids and member_id in existing_ids:
            conn.execute(
                sa.text(
                    "INSERT INTO composite_actions (department_action_id, member_action_id, `order`) "
                    "VALUES (:dept_id, :member_id, :order)"
                ),
                {"dept_id": dept_id, "member_id": member_id, "order": order},
            )
        else:
            logger.warning(
                "Skipping composite action pair (%s, %s): missing action id(s) in this database", dept_id, member_id
            )

    # Drop the deprecated points views. Staging/prod has `member_event_history`,
    # whereas fresh databases from a1b2c3d4e5f6 have `members_points_history`.
    op.execute("DROP VIEW IF EXISTS members_points")
    op.execute("DROP VIEW IF EXISTS departments_points")
    op.execute("DROP VIEW IF EXISTS departments_points_history")
    op.execute("DROP VIEW IF EXISTS members_points_history")
    op.execute("DROP VIEW IF EXISTS member_event_history")


def downgrade() -> None:
    op.execute("""
        CREATE VIEW members_points AS
        SELECT
            m.id AS member_id,
            m.name AS member_name,
            COALESCE(SUM(CASE WHEN e.id IS NOT NULL THEN (COALESCE(a.points, 0) + COALESCE(mods.mod_value_sum, 0)) ELSE 0 END), 0) AS total_points
        FROM members m
        LEFT JOIN members_logs ml ON ml.member_id = m.id
        LEFT JOIN logs l ON l.id = ml.log_id
        LEFT JOIN events e ON e.id = l.event_id
            AND e.end_datetime > '2026-01-18'
            AND e.end_datetime < '2026-08-23'
            AND e.status <> 'draft'
        LEFT JOIN actions a ON a.id = l.action_id
        LEFT JOIN (
            SELECT mo.log_id AS log_id,
                   SUM(CASE WHEN mo.type = 'discount' THEN -ABS(COALESCE(mo.value, 0))
                            WHEN mo.type = 'bonus' THEN ABS(COALESCE(mo.value, 0))
                            ELSE COALESCE(mo.value, 0)
                       END) AS mod_value_sum
            FROM modifications mo
            GROUP BY mo.log_id
        ) mods ON mods.log_id = l.id
        GROUP BY m.id, m.name
        ORDER BY total_points DESC
    """)

    op.execute("""
        CREATE VIEW departments_points AS
        SELECT
            d.id AS department_id,
            d.name AS department_name,
            d.type AS department_type,
            d.ar_name AS ar_department_name,
            COALESCE(SUM(CASE WHEN e.id IS NOT NULL THEN ((COALESCE(a.points, 0) + COALESCE(m.bonus, 0)) - COALESCE(m.discount, 0)) ELSE 0 END), 0) AS total_points
        FROM departments d
        LEFT JOIN departments_logs dl ON dl.department_id = d.id
        LEFT JOIN logs l ON l.id = dl.log_id
        LEFT JOIN events e ON e.id = l.event_id
            AND e.end_datetime > '2026-01-18'
            AND e.end_datetime < '2026-08-23'
            AND e.status <> 'draft'
        LEFT JOIN actions a ON a.id = l.action_id
        LEFT JOIN (
            SELECT modifications.log_id AS log_id,
                   SUM(CASE WHEN modifications.type = 'bonus' THEN COALESCE(modifications.value, 0) ELSE 0 END) AS bonus,
                   SUM(CASE WHEN modifications.type = 'discount' THEN COALESCE(modifications.value, 0) ELSE 0 END) AS discount
            FROM modifications
            GROUP BY modifications.log_id
        ) m ON m.log_id = l.id
        GROUP BY d.id, d.name, d.type, d.ar_name
        ORDER BY total_points DESC
    """)

    op.execute("""
        CREATE VIEW departments_points_history AS
        SELECT
            dl.department_id AS department_id,
            d.name AS department_name,
            d.ar_name AS ar_department_name,
            l.event_id AS event_id,
            e.name AS event_name,
            e.start_datetime AS start_datetime,
            e.end_datetime AS end_datetime,
            e.status AS status,
            a.action_name AS action_name,
            a.ar_action_name AS ar_action_name,
            e.location_type AS location_type,
            SUM(COALESCE(a.points, 0) + COALESCE(mods.mod_value_sum, 0)) AS points
        FROM departments_logs dl
        JOIN departments d ON d.id = dl.department_id
        JOIN logs l ON l.id = dl.log_id
        JOIN events e ON e.id = l.event_id
        JOIN actions a ON a.id = l.action_id
        LEFT JOIN (
            SELECT mo.log_id AS log_id,
                   SUM(CASE WHEN mo.type = 'discount' THEN -ABS(COALESCE(mo.value, 0))
                            WHEN mo.type = 'bonus' THEN ABS(COALESCE(mo.value, 0))
                            ELSE COALESCE(mo.value, 0)
                       END) AS mod_value_sum
            FROM modifications mo
            GROUP BY mo.log_id
        ) mods ON mods.log_id = l.id
        WHERE e.end_datetime > '2026-01-18'
          AND e.end_datetime < '2026-08-23'
          AND e.status <> 'draft'
        GROUP BY dl.department_id, d.name, d.ar_name, l.event_id, e.name, e.start_datetime, e.end_datetime, l.action_id, a.action_name, a.ar_action_name
        ORDER BY e.start_datetime DESC
    """)

    op.execute("""
        CREATE VIEW members_points_history AS
        WITH log_modifications AS (
            SELECT modifications.log_id AS log_id,
                   SUM(CASE WHEN modifications.type = 'discount' THEN -ABS(COALESCE(modifications.value, 0))
                            WHEN modifications.type = 'bonus' THEN ABS(COALESCE(modifications.value, 0))
                            ELSE COALESCE(modifications.value, 0)
                       END) AS mod_value_sum
            FROM modifications
            GROUP BY modifications.log_id
        )
        SELECT
            m.id AS member_id,
            m.name AS member_name,
            e.id AS event_id,
            e.name AS event_name,
            e.start_datetime AS start_datetime,
            e.end_datetime AS end_datetime,
            e.location_type AS location_type,
            SUM(COALESCE(a.points, 0) + COALESCE(lm.mod_value_sum, 0)) AS points,
            GROUP_CONCAT(DISTINCT a.action_name ORDER BY a.action_name ASC SEPARATOR ', ') AS action_name,
            GROUP_CONCAT(DISTINCT a.ar_action_name ORDER BY a.action_name ASC SEPARATOR ', ') AS ar_action_name
        FROM members m
        JOIN members_logs ml ON m.id = ml.member_id
        JOIN logs l ON ml.log_id = l.id
        JOIN events e ON l.event_id = e.id
        JOIN actions a ON l.action_id = a.id
        LEFT JOIN log_modifications lm ON l.id = lm.log_id
        WHERE e.end_datetime > '2026-01-18'
          AND e.end_datetime < '2026-08-23'
          AND e.status <> 'draft'
        GROUP BY m.id, m.name, e.id, e.name, e.start_datetime, e.end_datetime
        ORDER BY e.start_datetime DESC
    """)

    op.drop_table("composite_actions")
    op.drop_column("actions", "is_attendable")

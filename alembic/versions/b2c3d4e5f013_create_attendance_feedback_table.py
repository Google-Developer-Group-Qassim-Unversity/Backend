"""create attendance_feedback table and seed attendance.feedback_view permission

Revision ID: b2c3d4e5f013
Revises: a1b2c3d4f010
Create Date: 2026-12-23 00:50:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "b2c3d4e5f013"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4f010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_TYPE = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
PERM_KEY = "attendance.feedback_view"


def upgrade() -> None:
    op.create_table(
        "attendance_feedback",
        sa.Column("id", UUID_TYPE, nullable=False),
        sa.Column("event_id", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("member_id", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("rating", mysql.TINYINT(unsigned=True), nullable=False),
        sa.Column("comment", mysql.TEXT(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_attendance_feedback_event", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["member_id"], ["members.id"], name="fk_attendance_feedback_member", ondelete="CASCADE"
        ),
        sa.CheckConstraint("rating >= 1 AND rating <= 5", name="ck_attendance_feedback_rating"),
        sa.UniqueConstraint("event_id", "member_id", name="uq_attendance_feedback_event_member"),
    )
    op.create_index("ix_attendance_feedback_event_id", "attendance_feedback", ["event_id"])
    op.create_index("fk_attendance_feedback_member", "attendance_feedback", ["member_id"])

    conn = op.get_bind()
    conn.execute(
        sa.text(
            "INSERT IGNORE INTO shared_permissions (permission, added_by) "
            "SELECT :perm, added_by FROM shared_permissions WHERE permission = 'attendance.take'"
        ),
        {"perm": PERM_KEY},
    )
    conn.execute(
        sa.text(
            "INSERT IGNORE INTO department_permissions (department_id, permission, added_by) "
            "SELECT department_id, :perm, added_by FROM department_permissions WHERE permission = 'attendance.take'"
        ),
        {"perm": PERM_KEY},
    )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM permission_grants WHERE permission = :perm"), {"perm": PERM_KEY})
    conn.execute(sa.text("DELETE FROM department_permissions WHERE permission = :perm"), {"perm": PERM_KEY})
    conn.execute(sa.text("DELETE FROM shared_permissions WHERE permission = :perm"), {"perm": PERM_KEY})
    op.drop_table("attendance_feedback")

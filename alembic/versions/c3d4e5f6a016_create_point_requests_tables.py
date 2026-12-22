"""create point_requests and point_request_recipients tables and seed permissions

Revision ID: c3d4e5f6a016
Revises: b2c3d4e5f013
Create Date: 2026-12-23 00:55:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "c3d4e5f6a016"
down_revision: Union[str, Sequence[str], None] = "b2c3d4e5f013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_TYPE = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
REQUEST_PERM = "points.request"
REVIEW_PERM = "points.request_review"


def upgrade() -> None:
    op.create_table(
        "point_requests",
        sa.Column("id", UUID_TYPE, nullable=False),
        sa.Column("title", sa.String(150), nullable=False),
        sa.Column("reason", mysql.TEXT(), nullable=True),
        sa.Column(
            "recipient_type", sa.Enum("member", "department", name="point_request_recipient_type"), nullable=False
        ),
        sa.Column("points", mysql.BIGINT(), nullable=False),
        sa.Column("source_action_id", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("label_en", sa.String(150), nullable=True),
        sa.Column("label_ar", sa.String(150), nullable=True),
        sa.Column("event_id", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("semester_id", UUID_TYPE, nullable=False),
        sa.Column("given_at", sa.DateTime(), nullable=False),
        sa.Column("is_public", mysql.TINYINT(1), nullable=False, server_default=sa.text("'1'")),
        sa.Column(
            "status",
            sa.Enum("pending", "approved", "rejected", name="point_request_status"),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("requested_by", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("reviewed_by", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("review_note", sa.String(500), nullable=True),
        sa.Column("bonus_id", UUID_TYPE, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["source_action_id"], ["actions.id"], name="fk_point_requests_source_action", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_point_requests_event", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["semester_id"], ["semesters.id"], name="fk_point_requests_semester", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"], ["members.id"], name="fk_point_requests_requested_by", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"], ["members.id"], name="fk_point_requests_reviewed_by", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["bonus_id"], ["bonuses.id"], name="fk_point_requests_bonus", ondelete="SET NULL"),
    )
    op.create_index("ix_point_requests_status_created", "point_requests", ["status", "created_at"])
    op.create_index("ix_point_requests_requester_created", "point_requests", ["requested_by", "created_at"])
    op.create_index("fk_point_requests_source_action", "point_requests", ["source_action_id"])
    op.create_index("fk_point_requests_event", "point_requests", ["event_id"])
    op.create_index("fk_point_requests_semester", "point_requests", ["semester_id"])
    op.create_index("fk_point_requests_reviewed_by", "point_requests", ["reviewed_by"])
    op.create_index("fk_point_requests_bonus", "point_requests", ["bonus_id"])

    op.create_table(
        "point_request_recipients",
        sa.Column("id", UUID_TYPE, nullable=False),
        sa.Column("request_id", UUID_TYPE, nullable=False),
        sa.Column("member_id", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("department_id", mysql.INTEGER(unsigned=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["request_id"], ["point_requests.id"], name="fk_point_request_recipients_request", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["member_id"], ["members.id"], name="fk_point_request_recipients_member", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_point_request_recipients_department", ondelete="CASCADE"
        ),
        sa.CheckConstraint(
            "(member_id IS NOT NULL) <> (department_id IS NOT NULL)", name="ck_point_request_recipients_xor"
        ),
    )
    op.create_index(
        "uq_point_request_recipients_req_member", "point_request_recipients", ["request_id", "member_id"], unique=True
    )
    op.create_index(
        "uq_point_request_recipients_req_dept", "point_request_recipients", ["request_id", "department_id"], unique=True
    )
    op.create_index("fk_point_request_recipients_member", "point_request_recipients", ["member_id"])
    op.create_index("fk_point_request_recipients_department", "point_request_recipients", ["department_id"])

    conn = op.get_bind()
    conn.execute(sa.text("INSERT IGNORE INTO shared_permissions (permission) VALUES (:perm)"), {"perm": REQUEST_PERM})
    conn.execute(
        sa.text(
            "INSERT IGNORE INTO shared_permissions (permission, added_by) "
            "SELECT :perm, added_by FROM shared_permissions WHERE permission = 'points.custom'"
        ),
        {"perm": REVIEW_PERM},
    )
    conn.execute(
        sa.text(
            "INSERT IGNORE INTO department_permissions (department_id, permission, added_by) "
            "SELECT department_id, :perm, added_by FROM department_permissions WHERE permission = 'points.custom'"
        ),
        {"perm": REVIEW_PERM},
    )


def downgrade() -> None:
    conn = op.get_bind()
    for perm in (REQUEST_PERM, REVIEW_PERM):
        conn.execute(sa.text("DELETE FROM permission_grants WHERE permission = :perm"), {"perm": perm})
        conn.execute(sa.text("DELETE FROM department_permissions WHERE permission = :perm"), {"perm": perm})
        conn.execute(sa.text("DELETE FROM shared_permissions WHERE permission = :perm"), {"perm": perm})
    op.drop_table("point_request_recipients")
    op.drop_table("point_requests")

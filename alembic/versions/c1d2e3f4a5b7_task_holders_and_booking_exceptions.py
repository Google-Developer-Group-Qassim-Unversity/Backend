"""Say who has a team's task, warn before a hold ends, and let departments ask for late or closed days.

Only adds: columns on ``event_requests`` and ``event_request_tasks``, a value at the end of the
notification kinds, and ``booking_exceptions``. No existing row changes meaning.

Revision ID: c1d2e3f4a5b7
Revises: b9c0d1e2f3a4
Create Date: 2026-12-24 12:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "c1d2e3f4a5b7"
down_revision: Union[str, Sequence[str], None] = "b9c0d1e2f3a4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_CHAR = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
ID = mysql.INTEGER(unsigned=True)
TEXT = mysql.TEXT(charset="utf8mb4", collation="utf8mb4_0900_ai_ci")

KINDS = (
    "request_received",
    "dates_banned",
    "hold_expired",
    "returned",
    "task_done",
    "media_received",
    "ready_to_publish",
    "dates_changed",
    "overridden",
    "cancelled",
    "confirmation_changed",
    "request_amended",
    "task_reopened",
)


def _kinds(*values: str) -> None:
    op.alter_column("pipeline_notifications", "kind", existing_nullable=False, type_=sa.Enum(*values))


def upgrade() -> None:
    op.add_column("event_requests", sa.Column("hold_warned_at", sa.DateTime(), nullable=True))
    op.add_column("event_request_tasks", sa.Column("taken_by", ID, nullable=True))
    op.add_column("event_request_tasks", sa.Column("taken_at", sa.DateTime(), nullable=True))
    op.add_column("event_request_tasks", sa.Column("expected_on", sa.Date(), nullable=True))
    op.create_index("fk_event_request_tasks_taken_by", "event_request_tasks", ["taken_by"])
    op.create_foreign_key(
        "fk_event_request_tasks_taken_by", "event_request_tasks", "members", ["taken_by"], ["id"], ondelete="SET NULL"
    )
    _kinds(*KINDS, "hold_ending")
    op.create_table(
        "booking_exceptions",
        sa.Column("id", UUID_CHAR, primary_key=True),
        sa.Column("department_id", ID, nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("reason", TEXT, nullable=False),
        sa.Column(
            "status",
            sa.Enum("pending", "approved", "declined", "withdrawn"),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("requested_by", ID, nullable=False),
        sa.Column("requested_at", sa.DateTime(), nullable=False),
        sa.Column("answered_by", ID, nullable=True),
        sa.Column("answered_at", sa.DateTime(), nullable=True),
        sa.Column("answer", TEXT, nullable=True),
        sa.Column("request_id", UUID_CHAR, nullable=True),
        sa.ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_booking_exceptions_department", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"], ["members.id"], name="fk_booking_exceptions_requested_by", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["answered_by"], ["members.id"], name="fk_booking_exceptions_answered_by", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["request_id"], ["event_requests.id"], name="fk_booking_exceptions_request", ondelete="SET NULL"
        ),
        sa.CheckConstraint("end_date >= start_date", name="ck_booking_exceptions_dates"),
        sa.Index("ix_booking_exceptions_status", "status", "requested_at"),
        sa.Index("ix_booking_exceptions_department", "department_id", "requested_at"),
        sa.Index("fk_booking_exceptions_requested_by", "requested_by"),
        sa.Index("fk_booking_exceptions_answered_by", "answered_by"),
        sa.Index("fk_booking_exceptions_request", "request_id"),
    )


def downgrade() -> None:
    op.drop_table("booking_exceptions")
    op.execute("DELETE FROM pipeline_notifications WHERE kind = 'hold_ending'")
    _kinds(*KINDS)
    op.drop_constraint("fk_event_request_tasks_taken_by", "event_request_tasks", type_="foreignkey")
    op.drop_index("fk_event_request_tasks_taken_by", table_name="event_request_tasks")
    for column in ("expected_on", "taken_at", "taken_by"):
        op.drop_column("event_request_tasks", column)
    op.drop_column("event_requests", "hold_warned_at")

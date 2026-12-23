"""add event recommendations and submissions recommend permission

Revision ID: ce7e3a4567d0
Revises: 45a9183e23b0
Create Date: 2026-12-23 00:35:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql


revision: str = "ce7e3a4567d0"
down_revision: Union[str, Sequence[str], None] = "45a9183e23b0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_TYPE = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
PERM_KEY = "submissions.recommend"


def upgrade() -> None:
    op.create_table(
        "event_recommendations",
        sa.Column("id", UUID_TYPE, nullable=False),
        sa.Column("event_id", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("member_id", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("recommended_by", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("note", sa.String(300), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_event_recommendations_event", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["member_id"], ["members.id"], name="fk_event_recommendations_member", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["recommended_by"], ["members.id"], name="fk_event_recommendations_recommended_by", ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "event_id", "member_id", "recommended_by", name="uq_event_recommendations_event_member_recommender"
        ),
    )
    op.create_index("ix_event_recommendations_event_member", "event_recommendations", ["event_id", "member_id"])

    conn = op.get_bind()
    conn.execute(sa.text("INSERT IGNORE INTO shared_permissions (permission) VALUES (:perm)"), {"perm": PERM_KEY})


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM permission_grants WHERE permission = :perm"), {"perm": PERM_KEY})
    conn.execute(sa.text("DELETE FROM department_permissions WHERE permission = :perm"), {"perm": PERM_KEY})
    conn.execute(sa.text("DELETE FROM shared_permissions WHERE permission = :perm"), {"perm": PERM_KEY})
    op.drop_index("ix_event_recommendations_event_member", table_name="event_recommendations")
    op.drop_table("event_recommendations")

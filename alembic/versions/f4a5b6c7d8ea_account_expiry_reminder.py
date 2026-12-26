"""Add the account expiry reminder (GDG-51), switched off.

Only adds tables: the switch, and which reminders each member already got.
Tables left by an upgrade that was cut off halfway are made again: nothing has written to them yet.

Revision ID: f4a5b6c7d8ea
Revises: e3f4a5b6c7d9
Create Date: 2026-12-24 19:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "f4a5b6c7d8ea"
down_revision: Union[str, Sequence[str], None] = "e3f4a5b6c7d9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ID = mysql.INTEGER(unsigned=True)


def upgrade() -> None:
    op.drop_table("expiry_reminders", if_exists=True)
    op.drop_table("automatic_emails", if_exists=True)
    op.create_table(
        "automatic_emails",
        sa.Column("name", sa.String(32), primary_key=True),
        sa.Column("enabled", mysql.TINYINT(1), nullable=False, server_default=sa.text("'0'")),
        sa.Column("changed_by", ID, nullable=True),
        sa.Column("changed_at", sa.DateTime(), nullable=True),
        sa.Column("last_run_on", sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(
            ["changed_by"], ["members.id"], name="fk_automatic_emails_changed_by", ondelete="SET NULL"
        ),
        sa.Index("fk_automatic_emails_changed_by", "changed_by"),
    )
    op.create_table(
        "expiry_reminders",
        sa.Column("id", mysql.CHAR(36, charset="ascii", collation="ascii_bin"), primary_key=True),
        sa.Column("member_id", ID, nullable=False),
        sa.Column("number", mysql.TINYINT(), nullable=False),
        sa.Column("sent_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_expiry_reminders_member", ondelete="CASCADE"),
        sa.Index("uq_expiry_reminders_member_number", "member_id", "number", unique=True),
    )
    op.execute("INSERT INTO automatic_emails (name) VALUES ('account-expiry')")


def downgrade() -> None:
    op.drop_table("expiry_reminders")
    op.drop_table("automatic_emails")

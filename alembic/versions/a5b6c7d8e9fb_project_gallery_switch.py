"""Add the project gallery's switch, off.

Only adds a table. One left by an upgrade that was cut off halfway is made again: nothing has written to it yet.

Revision ID: a5b6c7d8e9fb
Revises: f4a5b6c7d8ea
Create Date: 2027-01-01 20:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "a5b6c7d8e9fb"
down_revision: Union[str, Sequence[str], None] = "f4a5b6c7d8ea"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_table("feature_switches", if_exists=True)
    op.create_table(
        "feature_switches",
        sa.Column("name", sa.String(32), primary_key=True),
        sa.Column("enabled", mysql.TINYINT(1), nullable=False, server_default=sa.text("'0'")),
        sa.Column("changed_by", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("changed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["changed_by"], ["members.id"], name="fk_feature_switches_changed_by", ondelete="SET NULL"
        ),
        sa.Index("fk_feature_switches_changed_by", "changed_by"),
    )
    op.execute("INSERT INTO feature_switches (name) VALUES ('project-gallery')")


def downgrade() -> None:
    op.drop_table("feature_switches")

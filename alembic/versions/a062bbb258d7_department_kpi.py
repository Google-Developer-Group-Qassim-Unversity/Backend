"""department KPI points (GDG-59)

- ``event_request_tasks`` gets ``kpi`` (JSON): the items the team ticked
  (hospitality, bus, organisation, campaign, coverage), whether it finished on
  time, and the bonus grant its points live on (app/services/pipeline_kpi.py).
- New ``monthly_targets``: one row per month pointing at the bonus that holds
  each department's monthly target points.

Additive only: no data moves, nothing to check first.

Revision ID: a062bbb258d7
Revises: cbb16f38b2b9
Create Date: 2026-12-07 12:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "a062bbb258d7"
down_revision: Union[str, Sequence[str], None] = "cbb16f38b2b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = mysql.CHAR(36, charset="ascii", collation="ascii_bin")


def upgrade() -> None:
    op.add_column("event_request_tasks", sa.Column("kpi", sa.JSON(), nullable=True))
    op.create_table(
        "monthly_targets",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("bonus_id", UUID, nullable=False),
        sa.Column("set_by", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("set_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["bonus_id"], ["bonuses.id"], name="fk_monthly_targets_bonus", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["set_by"], ["members.id"], name="fk_monthly_targets_set_by", ondelete="SET NULL"),
        sa.Index("uq_monthly_targets_month", "month", unique=True),
        sa.Index("fk_monthly_targets_bonus", "bonus_id"),
        sa.Index("fk_monthly_targets_set_by", "set_by"),
    )


def downgrade() -> None:
    op.drop_table("monthly_targets")
    op.drop_column("event_request_tasks", "kpi")

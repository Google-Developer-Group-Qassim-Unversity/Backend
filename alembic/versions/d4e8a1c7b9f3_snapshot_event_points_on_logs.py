"""snapshot event points on logs (GDG-25)

An event's points came from ``actions.points`` at read time, so editing an
action's points rewrote every past event that used it, in every semester.
``logs.points`` now holds the action's points as they were when the log was
created (or when the event's points tier last changed), and the points queries
read it instead of ``actions.points``.

The backfill copies each log's current ``actions.points``, which is exactly what
every event is worth today, so no total changes.

Revision ID: d4e8a1c7b9f3
Revises: a062bbb258d7
Create Date: 2026-12-12 02:00:00.000000
"""

import logging
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "d4e8a1c7b9f3"
down_revision: Union[str, Sequence[str], None] = "a062bbb258d7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")


def upgrade() -> None:
    bind = op.get_bind()
    # Checked before any DDL: a log without an action cannot be backfilled, and
    # the NOT NULL below would fail after the column already exists.
    orphans = bind.execute(
        sa.text("SELECT COUNT(*) FROM logs l LEFT JOIN actions a ON a.id = l.action_id WHERE a.id IS NULL")
    ).scalar_one()
    if orphans:
        raise RuntimeError(f"{orphans} logs point at a missing action; fix them before snapshotting points")

    op.add_column("logs", sa.Column("points", mysql.INTEGER(), nullable=True))
    updated = bind.execute(sa.text("UPDATE logs l JOIN actions a ON a.id = l.action_id SET l.points = a.points"))
    logger.info("Snapshotted points on %s logs", updated.rowcount)
    op.alter_column("logs", "points", existing_type=mysql.INTEGER(), nullable=False)


def downgrade() -> None:
    # Points go back to being read from actions.points. Any event whose snapshot
    # differs from its action's current points takes the action's value again.
    op.drop_column("logs", "points")

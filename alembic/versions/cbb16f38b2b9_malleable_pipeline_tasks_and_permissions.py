"""malleable pipeline tasks and permissions

- ``event_request_tasks`` gets ``reopened_at`` and ``last_change`` (JSON) so each
  team station shows what changed since the team last finished.
- ``pipeline_history.action`` adds ``amended``, ``task_reopened``, and
  ``event_synced_back``.
- ``pipeline_notifications.kind`` adds ``request_amended`` and ``task_reopened``.
- Seeds ``pipeline.edit_event_settings`` to ``shared_permissions`` (if
  ``pipeline.request`` is shared) and to every department holding
  ``pipeline.request`` in ``department_permissions``. Every other new malleable
  pipeline permission starts super-admin-only.

Revision ID: cbb16f38b2b9
Revises: a7b8c9d0e1f2
Create Date: 2026-12-04 11:16:02.561212
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "cbb16f38b2b9"
down_revision: Union[str, Sequence[str], None] = "a7b8c9d0e1f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_ACTIONS = (
    "booked",
    "redated",
    "details_edited",
    "brief_edited",
    "submitted",
    "returned",
    "resubmitted",
    "cancelled",
    "confirmation_edited",
    "dates_moved",
    "poster_uploaded",
    "task_done",
    "published",
    "hold_expired",
    "dates_banned",
    "penalty_grown",
    "days_banned",
    "days_unbanned",
    "event_deleted",
    "overridden",
    "request_deleted",
    "block_edited",
)
NEW_ACTIONS = ("amended", "task_reopened", "event_synced_back")

OLD_KINDS = (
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
)
NEW_KINDS = ("request_amended", "task_reopened")


def upgrade() -> None:
    """Upgrade schema and seed pipeline.edit_event_settings alongside pipeline.request."""
    op.add_column("event_request_tasks", sa.Column("reopened_at", sa.DateTime(), nullable=True))
    op.add_column("event_request_tasks", sa.Column("last_change", sa.JSON(), nullable=True))

    op.alter_column(
        "pipeline_history",
        "action",
        existing_type=sa.Enum(*OLD_ACTIONS, name="pipelinehistoryaction"),
        type_=sa.Enum(*OLD_ACTIONS, *NEW_ACTIONS, name="pipelinehistoryaction"),
        existing_nullable=False,
    )
    op.alter_column(
        "pipeline_notifications",
        "kind",
        existing_type=sa.Enum(*OLD_KINDS, name="pipelinenotificationkind"),
        type_=sa.Enum(*OLD_KINDS, *NEW_KINDS, name="pipelinenotificationkind"),
        existing_nullable=False,
    )

    conn = op.get_bind()
    # Seed pipeline.edit_event_settings wherever pipeline.request is held today.
    conn.execute(
        sa.text(
            "INSERT IGNORE INTO shared_permissions (permission, added_by) "
            "SELECT 'pipeline.edit_event_settings', added_by "
            "FROM shared_permissions WHERE permission = 'pipeline.request'"
        )
    )
    conn.execute(
        sa.text(
            "INSERT IGNORE INTO department_permissions (department_id, permission, added_by) "
            "SELECT department_id, 'pipeline.edit_event_settings', added_by "
            "FROM department_permissions WHERE permission = 'pipeline.request'"
        )
    )


def downgrade() -> None:
    """Downgrade schema."""
    conn = op.get_bind()
    for table in ("shared_permissions", "department_permissions", "permission_grants"):
        conn.execute(sa.text(f"DELETE FROM {table} WHERE permission = 'pipeline.edit_event_settings'"))

    op.execute("DELETE FROM pipeline_notifications WHERE kind IN ('request_amended', 'task_reopened')")
    op.alter_column(
        "pipeline_notifications",
        "kind",
        existing_type=sa.Enum(*OLD_KINDS, *NEW_KINDS, name="pipelinenotificationkind"),
        type_=sa.Enum(*OLD_KINDS, name="pipelinenotificationkind"),
        existing_nullable=False,
    )

    op.execute("DELETE FROM pipeline_history WHERE action IN ('amended', 'task_reopened', 'event_synced_back')")
    op.alter_column(
        "pipeline_history",
        "action",
        existing_type=sa.Enum(*OLD_ACTIONS, *NEW_ACTIONS, name="pipelinehistoryaction"),
        type_=sa.Enum(*OLD_ACTIONS, name="pipelinehistoryaction"),
        existing_nullable=False,
    )

    op.drop_column("event_request_tasks", "last_change")
    op.drop_column("event_request_tasks", "reopened_at")

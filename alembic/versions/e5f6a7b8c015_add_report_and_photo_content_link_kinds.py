"""Add report and photo values to event_content_links.kind for Media uploads (Row 15).

Revision ID: e5f6a7b8c015
Revises: d4e5f6a7b010
Create Date: 2026-12-23 06:20:00.000000
"""

from typing import Sequence, Union

from alembic import op

revision: str = "e5f6a7b8c015"
down_revision: Union[str, Sequence[str], None] = "d4e5f6a7b010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE event_content_links "
        "MODIFY COLUMN kind ENUM('slides', 'recording', 'other', 'report', 'photo') NOT NULL"
    )


def downgrade() -> None:
    op.execute("UPDATE event_content_links SET kind = 'other' WHERE kind IN ('report', 'photo')")
    op.execute("ALTER TABLE event_content_links MODIFY COLUMN kind ENUM('slides', 'recording', 'other') NOT NULL")

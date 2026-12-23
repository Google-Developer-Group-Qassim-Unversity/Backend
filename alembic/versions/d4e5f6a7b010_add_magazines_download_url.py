"""add optional download_url to magazines and backfill seeded Website issues

Revision ID: d4e5f6a7b010
Revises: c3d4e5f6a016
Create Date: 2026-12-23 05:45:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4e5f6a7b010"
down_revision: Union[str, Sequence[str], None] = "c3d4e5f6a016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SEEDED_DOWNLOAD_URLS = [
    ("gdg-volume-1", "https://cdnm.heyzine.com/files/uploaded/v3/4717de5304387ca163598b0fd1dbe640f160190f.pdf"),
    ("gdg-volume-2", "https://cdnm.heyzine.com/files/uploaded/cccf4781dbe96b27a45ee41b25b60fe958fc1f6d.pdf"),
    ("gdg-volume-3", "https://cdnm.heyzine.com/files/uploaded/5bc6bcb06a812e52ccf2f4e7206603e338b75cc4.pdf"),
    ("gdg-volume-6", "https://cdnm.heyzine.com/files/uploaded/v3/5bfd5b6f7d8e13a9bca09cb5e045f8140a170941.pdf"),
]


def upgrade() -> None:
    op.add_column("magazines", sa.Column("download_url", sa.String(500), nullable=True))
    conn = op.get_bind()
    for slug, url in SEEDED_DOWNLOAD_URLS:
        conn.execute(
            sa.text("UPDATE magazines SET download_url = :url WHERE slug = :slug AND download_url IS NULL"),
            {"slug": slug, "url": url},
        )


def downgrade() -> None:
    op.drop_column("magazines", "download_url")

"""create magazines table and seed initial Website issues

Revision ID: a1b2c3d4f010
Revises: ce7e3a4567d0
Create Date: 2026-12-23 00:45:00.000000
"""

from datetime import date
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "a1b2c3d4f010"
down_revision: Union[str, Sequence[str], None] = "ce7e3a4567d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_TYPE = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
PERM_KEY = "magazines.manage"

# Seeded from gdg-members-app/lib/magazines.ts so existing /magazines/[id] links keep working.
INITIAL_MAGAZINES = [
    {
        "id": "0199a100-0000-7000-8000-000000000001",
        "slug": "gdg-volume-1",
        "title": "مجلة قوقل لشهر سبتمبر 2025",
        "description": "",
        "pdf_url": "https://heyzine.com/flip-book/4717de5304.html",
        "cover_image": "/magazine/picV1.jpg",
        "publish_date": date(2025, 10, 3),
        "pages": 8,
    },
    {
        "id": "0199a100-0000-7000-8000-000000000002",
        "slug": "gdg-volume-2",
        "title": "مجلة قوقل لشهر أكتوبر 2025",
        "description": "",
        "pdf_url": "https://heyzine.com/flip-book/cccf4781db.html",
        "cover_image": "/magazine/picV2.jpg",
        "publish_date": date(2025, 11, 6),
        "pages": 12,
    },
    {
        "id": "0199a100-0000-7000-8000-000000000003",
        "slug": "gdg-volume-3",
        "title": "مجلة قوقل لشهر مارس 2026",
        "description": "",
        "pdf_url": "https://heyzine.com/flip-book/5bc6bcb06a.html",
        "cover_image": "/magazine/picV3.png",
        "publish_date": date(2026, 3, 24),
        "pages": 10,
    },
    {
        "id": "0199a100-0000-7000-8000-000000000006",
        "slug": "gdg-volume-6",
        "title": "مجلة قوقل لشهر سبتمبر 2026",
        "description": "",
        "pdf_url": "https://heyzine.com/flip-book/5bfd5b6f7d.html",
        "cover_image": "/magazine/picV6.jpg",
        "publish_date": date(2026, 10, 10),
        "pages": 16,
    },
]


def upgrade() -> None:
    op.create_table(
        "magazines",
        sa.Column("id", UUID_TYPE, nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", mysql.TEXT(), nullable=True),
        sa.Column("pdf_url", sa.String(500), nullable=False),
        sa.Column("cover_image", sa.String(500), nullable=False),
        sa.Column("publish_date", sa.Date(), nullable=False),
        sa.Column("pages", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("is_hidden", mysql.TINYINT(1), nullable=False, server_default=sa.text("'0'")),
        sa.Column("created_by", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["created_by"], ["members.id"], name="fk_magazines_created_by", ondelete="SET NULL"),
    )
    op.create_index("uq_magazines_slug", "magazines", ["slug"], unique=True)
    op.create_index("ix_magazines_visibility_date", "magazines", ["is_hidden", "publish_date"])
    op.create_index("fk_magazines_created_by", "magazines", ["created_by"])

    conn = op.get_bind()
    for mag in INITIAL_MAGAZINES:
        conn.execute(
            sa.text(
                "INSERT IGNORE INTO magazines "
                "(id, slug, title, description, pdf_url, cover_image, publish_date, pages, is_hidden) "
                "VALUES (:id, :slug, :title, :description, :pdf_url, :cover_image, :publish_date, :pages, 0)"
            ),
            mag,
        )


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM permission_grants WHERE permission = :perm"), {"perm": PERM_KEY})
    conn.execute(sa.text("DELETE FROM department_permissions WHERE permission = :perm"), {"perm": PERM_KEY})
    conn.execute(sa.text("DELETE FROM shared_permissions WHERE permission = :perm"), {"perm": PERM_KEY})
    op.drop_table("magazines")

"""Magazine PDFs uploaded to our own storage, and the magazine that shows each one.

Revision ID: f6a7b8c9d020
Revises: e5f6a7b8c015
Create Date: 2026-12-23 17:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "f6a7b8c9d020"
down_revision: Union[str, Sequence[str], None] = "e5f6a7b8c015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_TYPE = mysql.CHAR(36, charset="ascii", collation="ascii_bin")


def upgrade() -> None:
    op.create_table(
        "magazine_files",
        sa.Column("id", UUID_TYPE, nullable=False),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("base_url", sa.String(300), nullable=False),
        sa.Column("status", sa.Enum("processing", "ready", "failed"), nullable=False),
        sa.Column("page_count", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("pages_ready", mysql.INTEGER(unsigned=True), nullable=False, server_default=sa.text("'0'")),
        sa.Column("page_width", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("page_height", mysql.INTEGER(unsigned=True), nullable=False),
        sa.Column("direction", sa.Enum("rtl", "ltr"), nullable=False, server_default="rtl"),
        sa.Column("created_by", mysql.INTEGER(unsigned=True), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["created_by"], ["members.id"], name="fk_magazine_files_created_by", ondelete="SET NULL"
        ),
        sa.Index("fk_magazine_files_created_by", "created_by"),
    )
    op.add_column("magazines", sa.Column("file_id", UUID_TYPE, nullable=True))
    op.add_column("magazines", sa.Column("cover_page", mysql.INTEGER(unsigned=True), nullable=True))
    op.create_index("fk_magazines_file", "magazines", ["file_id"])
    op.create_foreign_key("fk_magazines_file", "magazines", "magazine_files", ["file_id"], ["id"])


def downgrade() -> None:
    # An uploaded magazine keeps its pdf_url, cover and page count, so it stays a valid row.
    op.drop_constraint("fk_magazines_file", "magazines", type_="foreignkey")
    op.drop_index("fk_magazines_file", table_name="magazines")
    op.drop_column("magazines", "cover_page")
    op.drop_column("magazines", "file_id")
    op.drop_table("magazine_files")

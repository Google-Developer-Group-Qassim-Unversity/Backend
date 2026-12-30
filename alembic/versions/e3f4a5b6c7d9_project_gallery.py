"""Add the project gallery (GDG-60, GDG-69): projects, their team, images, reviews and visits.

Only adds tables. Leaders and VPs get to review and hide their department's projects and choose which
of its events take them; the club-wide permissions stay with super admins until one is granted.

Tables left by an upgrade that was cut off halfway are made again: nothing has written to them yet.

Revision ID: e3f4a5b6c7d9
Revises: d2e3f4a5b6c8
Create Date: 2026-12-24 18:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "e3f4a5b6c7d9"
down_revision: Union[str, Sequence[str], None] = "d2e3f4a5b6c8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID_CHAR = mysql.CHAR(36, charset="ascii", collation="ascii_bin")
ID = mysql.INTEGER(unsigned=True)
NOW = sa.text("CURRENT_TIMESTAMP")
TOUCHED = sa.text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")

SEEDED = ("projects.review", "projects.hide", "projects.intake")
PERMISSIONS = (*SEEDED, "projects.review_all", "projects.feature", "projects.delete")
# In the order they can be dropped.
TABLES = (
    "project_visits",
    "gallery_visits",
    "project_event_settings",
    "project_reviews",
    "project_images",
    "project_teammates",
    "projects",
)


def upgrade() -> None:
    for table in TABLES:
        op.drop_table(table, if_exists=True)
    op.create_table(
        "projects",
        sa.Column("id", UUID_CHAR, primary_key=True),
        sa.Column("event_id", ID, nullable=True),
        sa.Column("event_name", sa.String(150), nullable=False),
        sa.Column("department_id", ID, nullable=True),
        sa.Column("owner_id", ID, nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("type", sa.Enum("software", "ai", "hardware", "design", "research", "other"), nullable=False),
        sa.Column("content", mysql.MEDIUMTEXT(), nullable=False),
        sa.Column("excerpt", sa.String(300), nullable=False, server_default=sa.text("''")),
        sa.Column("github_url", sa.String(200), nullable=True),
        sa.Column("references", sa.JSON(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("draft", "pending", "approved", "rejected"),
            nullable=False,
            server_default=sa.text("'draft'"),
        ),
        sa.Column("version", ID, nullable=False, server_default=sa.text("'1'")),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("edited_at", sa.DateTime(), nullable=True),
        sa.Column("hidden_at", sa.DateTime(), nullable=True),
        sa.Column("hidden_by", ID, nullable=True),
        sa.Column("featured_at", sa.DateTime(), nullable=True),
        sa.Column("featured_by", ID, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=TOUCHED),
        sa.ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_projects_event", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_projects_department", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["members.id"], name="fk_projects_owner", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["hidden_by"], ["members.id"], name="fk_projects_hidden_by", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["featured_by"], ["members.id"], name="fk_projects_featured_by", ondelete="SET NULL"),
        sa.Index("uq_projects_event_owner", "event_id", "owner_id", unique=True),
        sa.Index("ix_projects_status_published", "status", "published_at"),
        sa.Index("fk_projects_department", "department_id"),
        sa.Index("fk_projects_owner", "owner_id"),
        sa.Index("fk_projects_hidden_by", "hidden_by"),
        sa.Index("fk_projects_featured_by", "featured_by"),
    )
    op.create_table(
        "project_teammates",
        sa.Column("project_id", UUID_CHAR, primary_key=True),
        sa.Column("member_id", ID, primary_key=True, autoincrement=False),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name="fk_project_teammates_project", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_project_teammates_member", ondelete="CASCADE"),
        sa.Index("fk_project_teammates_member", "member_id"),
    )
    op.create_table(
        "project_images",
        sa.Column("id", UUID_CHAR, primary_key=True),
        sa.Column("project_id", UUID_CHAR, nullable=False),
        sa.Column("position", ID, nullable=True),
        sa.Column("width", ID, nullable=False),
        sa.Column("height", ID, nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name="fk_project_images_project", ondelete="CASCADE"),
        sa.Index("fk_project_images_project", "project_id"),
    )
    op.create_table(
        "project_reviews",
        sa.Column("id", UUID_CHAR, primary_key=True),
        sa.Column("project_id", UUID_CHAR, nullable=False),
        sa.Column("round", ID, nullable=False),
        sa.Column("submitted_at", sa.DateTime(), nullable=False),
        sa.Column("decision", sa.Enum("approved", "rejected"), nullable=True),
        sa.Column("reason", mysql.TEXT(), nullable=True),
        sa.Column("decided_by", ID, nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name="fk_project_reviews_project", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["decided_by"], ["members.id"], name="fk_project_reviews_decided_by", ondelete="SET NULL"
        ),
        sa.CheckConstraint(
            "decision IS NULL OR decision <> 'rejected' OR reason IS NOT NULL", name="ck_project_reviews_reason"
        ),
        sa.Index("uq_project_reviews_project_round", "project_id", "round", unique=True),
        sa.Index("fk_project_reviews_decided_by", "decided_by"),
    )
    op.create_table(
        "project_event_settings",
        sa.Column("event_id", ID, primary_key=True, autoincrement=False),
        sa.Column("accepts_projects", mysql.TINYINT(1), nullable=False),
        sa.Column("changed_by", ID, nullable=True),
        sa.Column("changed_at", sa.DateTime(), nullable=False, server_default=TOUCHED),
        sa.ForeignKeyConstraint(
            ["event_id"], ["events.id"], name="fk_project_event_settings_event", ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["changed_by"], ["members.id"], name="fk_project_event_settings_changed_by", ondelete="SET NULL"
        ),
        sa.Index("fk_project_event_settings_changed_by", "changed_by"),
    )
    op.create_table(
        "gallery_visits", sa.Column("day", sa.Date(), primary_key=True), sa.Column("visits", ID, nullable=False)
    )
    op.create_table(
        "project_visits",
        sa.Column("project_id", UUID_CHAR, primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("visits", ID, nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name="fk_project_visits_project", ondelete="CASCADE"),
    )
    for permission in SEEDED:
        op.get_bind().execute(
            sa.text("INSERT IGNORE INTO shared_permissions (permission) VALUES (:permission)"),
            {"permission": permission},
        )


def downgrade() -> None:
    for table in ("shared_permissions", "department_permissions", "permission_grants"):
        op.get_bind().execute(
            sa.text(f"DELETE FROM {table} WHERE permission IN :permissions").bindparams(
                sa.bindparam("permissions", expanding=True)
            ),
            {"permissions": list(PERMISSIONS)},
        )
    for table in TABLES:
        op.drop_table(table)

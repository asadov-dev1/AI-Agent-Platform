"""support access grants and managed docs/changelog content

Revision ID: c6e8a0b2d4f7
Revises: a8c0e2f4b6d8
Create Date: 2026-12-02

Three new, empty tables; no existing table is altered, so there is no
rewrite and no lock on hot tables:

* ``support_access_grants``: consent-based, time-limited support access.
* ``content_entries`` / ``content_revisions``: documentation pages and
  changelog entries managed from the control center, with an immutable
  revision per save.

The platform model policy is stored in the existing ``platform_settings``
table under the key ``model_policy`` and needs no schema change.

Downgrade drops the three tables (their data is lost; it exists only for
these features).
"""
import sqlalchemy as sa
from alembic import op

revision = "c6e8a0b2d4f7"
down_revision = "a8c0e2f4b6d8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "support_access_grants",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("requested_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column("duration_minutes", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending','approved','denied','revoked')", name="ck_support_access_grants_status"
        ),
        sa.CheckConstraint("duration_minutes BETWEEN 15 AND 1440", name="ck_support_access_grants_duration"),
    )
    op.create_index("ix_support_access_grants_user_id_id", "support_access_grants", ["user_id", "id"])
    op.create_index("ix_support_access_grants_requested_by_id", "support_access_grants", ["requested_by", "id"])

    op.create_table(
        "content_entries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("summary", sa.String(400), nullable=False, server_default=""),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("published_version", sa.Integer(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind IN ('docs','changelog')", name="ck_content_entries_kind"),
        sa.CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name="ck_content_entries_slug"),
        sa.UniqueConstraint("kind", "slug", name="uq_content_entries_kind_slug"),
    )
    op.create_index(
        "ix_content_entries_published", "content_entries", ["kind", "published_at"],
        postgresql_where=sa.text("published_version IS NOT NULL"),
    )

    op.create_table(
        "content_revisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("entry_id", sa.Integer(), sa.ForeignKey("content_entries.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("summary", sa.String(400), nullable=False, server_default=""),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("entry_id", "version", name="uq_content_revisions_entry_version"),
    )


def downgrade() -> None:
    op.drop_table("content_revisions")
    op.drop_index("ix_content_entries_published", table_name="content_entries")
    op.drop_table("content_entries")
    op.drop_index("ix_support_access_grants_requested_by_id", table_name="support_access_grants")
    op.drop_index("ix_support_access_grants_user_id_id", table_name="support_access_grants")
    op.drop_table("support_access_grants")

"""super admin control center: superadmin role, password-change flag,
soft deletion, platform settings and contact inbox

Revision ID: a8c0e2f4b6d8
Revises: f1c3e5a7b9d2
Create Date: 2026-12-02

* ``users.role`` may now be ``superadmin`` (check constraint replaced).
* ``users.must_change_password`` (NOT NULL, server default false) and
  ``users.deleted_at`` (nullable) are added. Both use constant/NULL
  defaults, so on PostgreSQL 11+ the ALTERs are metadata-only (no table
  rewrite). Dropping and re-adding the check constraint takes a short
  ACCESS EXCLUSIVE lock and validates existing rows (all are 'user' or
  'admin', which still pass).
* ``platform_settings`` (key/value JSONB, small) and
  ``contact_messages`` (public contact/support/feedback inbox) are new,
  empty tables.

Downgrade refuses to proceed while a superadmin exists (it would violate
the restored constraint); otherwise it drops the new tables and columns.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a8c0e2f4b6d8"
down_revision = "f1c3e5a7b9d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.create_check_constraint("ck_users_role", "users", "role IN ('user','admin','superadmin')")
    op.add_column(
        "users",
        sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("users", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "platform_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "contact_messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("subject", sa.String(200), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="new"),
        sa.Column("handled_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind IN ('contact','support','feedback','sales','security')", name="ck_contact_messages_kind"),
        sa.CheckConstraint("status IN ('new','handled','spam')", name="ck_contact_messages_status"),
    )
    op.create_index("ix_contact_messages_status_id", "contact_messages", ["status", "id"])


def downgrade() -> None:
    bind = op.get_bind()
    count = bind.execute(sa.text("SELECT count(*) FROM users WHERE role = 'superadmin'")).scalar_one()
    if count:
        raise RuntimeError("refusing to downgrade: superadmin accounts exist; demote them first")
    op.drop_index("ix_contact_messages_status_id", table_name="contact_messages")
    op.drop_table("contact_messages")
    op.drop_table("platform_settings")
    op.drop_column("users", "deleted_at")
    op.drop_column("users", "must_change_password")
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.create_check_constraint("ck_users_role", "users", "role IN ('user','admin')")

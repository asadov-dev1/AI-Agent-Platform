"""computer use & browser automation: sessions, actions, browser sandbox runtime

Revision ID: c9e3f5a7b1d2
Revises: b8d2e4f6a1c3
Create Date: 2026-11-16

Adds two new tables (no impact on existing data) and widens the
``sandboxes.runtime`` CHECK to allow ``browser`` (brief ACCESS EXCLUSIVE lock
on ``sandboxes``; the new constraint is a superset, so existing rows stay
valid). Older application versions never write the new runtime.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c9e3f5a7b1d2"
down_revision = "b8d2e4f6a1c3"
branch_labels = None
depends_on = None

_JSON_LIST = sa.text("'[]'::jsonb")


def upgrade() -> None:
    op.create_table(
        "browser_sessions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("scope_key", sa.String(64), nullable=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        sa.Column("current_url", sa.Text(), nullable=True),
        sa.Column("title", sa.String(300), nullable=True),
        sa.Column("allowed_domains", postgresql.JSONB(), nullable=False, server_default=_JSON_LIST),
        sa.Column("storage_state_enc", sa.Text(), nullable=True),
        sa.Column("last_elements", postgresql.JSONB(), nullable=False, server_default=_JSON_LIST),
        sa.Column("action_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('active','closed')", name="ck_browser_sessions_status"),
    )
    op.create_index("ix_browser_sessions_owner_status", "browser_sessions", ["owner_id", "status"])
    op.create_index("ix_browser_sessions_owner_scope", "browser_sessions", ["owner_id", "scope_key"])
    op.create_table(
        "browser_actions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("session_id", sa.Integer(), sa.ForeignKey("browser_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sandbox_id", sa.Integer(), sa.ForeignKey("sandboxes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("approval_id", sa.Integer(), sa.ForeignKey("tool_approvals.id", ondelete="SET NULL"), nullable=True),
        sa.Column("requested_by", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="queued"),
        sa.Column("steps", postgresql.JSONB(), nullable=False, server_default=_JSON_LIST),
        sa.Column("sensitive_category", sa.String(32), nullable=True),
        sa.Column("results", postgresql.JSONB(), nullable=False, server_default=_JSON_LIST),
        sa.Column("violations", postgresql.JSONB(), nullable=False, server_default=_JSON_LIST),
        sa.Column("error_code", sa.String(32), nullable=True),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("title", sa.String(300), nullable=True),
        sa.Column("page_text", sa.Text(), nullable=True),
        sa.Column("elements", postgresql.JSONB(), nullable=False, server_default=_JSON_LIST),
        sa.Column("screenshot", sa.LargeBinary(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued','running','completed','failed','blocked','cancelled','timed_out')",
            name="ck_browser_actions_status",
        ),
        sa.CheckConstraint("requested_by IN ('user','agent','workflow')", name="ck_browser_actions_requested_by"),
    )
    op.create_index("ix_browser_actions_session_id", "browser_actions", ["session_id", "id"])
    op.create_index("ix_browser_actions_owner_id", "browser_actions", ["owner_id", "id"])
    op.create_index("ix_browser_actions_sandbox_id", "browser_actions", ["sandbox_id"])
    # Databases whose sandboxes table predates the named constraints carry
    # PostgreSQL's default name (sandboxes_runtime_check) instead of
    # ck_sandboxes_runtime; the deployed database is one of them. Drop the
    # check under either name, then recreate it under the canonical name.
    op.execute("ALTER TABLE sandboxes DROP CONSTRAINT IF EXISTS ck_sandboxes_runtime")
    op.execute("ALTER TABLE sandboxes DROP CONSTRAINT IF EXISTS sandboxes_runtime_check")
    op.create_check_constraint("ck_sandboxes_runtime", "sandboxes", "runtime IN ('python','node','browser')")


def downgrade() -> None:
    op.drop_table("browser_actions")
    op.drop_table("browser_sessions")
    op.execute("DELETE FROM sandboxes WHERE runtime = 'browser'")
    op.drop_constraint("ck_sandboxes_runtime", "sandboxes", type_="check")
    op.create_check_constraint("ck_sandboxes_runtime", "sandboxes", "runtime IN ('python','node')")

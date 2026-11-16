"""proactive intelligence: monitors, goals, notification preferences

Revision ID: d1a4b6c8e0f2
Revises: c9e3f5a7b1d2
Create Date: 2026-11-16

Adds new tables only; no existing table is altered, so older application
versions are unaffected and downgrade simply drops them.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "d1a4b6c8e0f2"
down_revision = "c9e3f5a7b1d2"
branch_labels = None
depends_on = None

_TS = lambda: sa.DateTime(timezone=True)  # noqa: E731
_NOW = sa.func.now()


def upgrade() -> None:
    op.create_table(
        "proactive_goals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("run_prompt", sa.Text(), nullable=True),
        sa.Column("importance", sa.Integer(), nullable=False, server_default=sa.text("3")),
        sa.Column("deadline_at", _TS(), nullable=True),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        sa.Column("progress", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("milestones", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("interval_minutes", sa.Integer(), nullable=True),
        sa.Column("next_run_at", _TS(), nullable=True),
        sa.Column("last_run_at", _TS(), nullable=True),
        sa.Column("last_run_id", sa.Integer(), sa.ForeignKey("workflow_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("last_run_synced", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("run_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", _TS(), server_default=_NOW, nullable=False),
        sa.Column("updated_at", _TS(), server_default=_NOW, nullable=False),
        sa.CheckConstraint("status IN ('active','paused','cancelled','completed')", name="ck_pgoals_status"),
        sa.CheckConstraint("importance BETWEEN 1 AND 5", name="ck_pgoals_importance"),
        sa.CheckConstraint("progress BETWEEN 0 AND 100", name="ck_pgoals_progress"),
        sa.CheckConstraint("interval_minutes IS NULL OR interval_minutes >= 15", name="ck_pgoals_interval"),
    )
    op.create_index("ix_pgoals_owner_id_id", "proactive_goals", ["owner_id", "id"])
    op.create_index(
        "ix_pgoals_due", "proactive_goals", ["next_run_at"],
        postgresql_where=sa.text("status = 'active' AND next_run_at IS NOT NULL"),
    )

    op.create_table(
        "monitors",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("goal_id", sa.Integer(), sa.ForeignKey("proactive_goals.id", ondelete="SET NULL"), nullable=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("target", sa.Text(), nullable=False),
        sa.Column("config", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("interval_minutes", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        sa.Column("trigger_event", sa.String(64), nullable=True),
        sa.Column("next_run_at", _TS(), nullable=True),
        sa.Column("last_checked_at", _TS(), nullable=True),
        sa.Column("last_changed_at", _TS(), nullable=True),
        sa.Column("last_hash", sa.String(64), nullable=True),
        sa.Column("last_snapshot", sa.Text(), nullable=True),
        sa.Column("sources", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("check_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", _TS(), server_default=_NOW, nullable=False),
        sa.Column("updated_at", _TS(), server_default=_NOW, nullable=False),
        sa.CheckConstraint("kind IN ('web','api','research')", name="ck_monitors_kind"),
        sa.CheckConstraint("status IN ('active','paused','cancelled')", name="ck_monitors_status"),
        sa.CheckConstraint("interval_minutes >= 5", name="ck_monitors_interval"),
    )
    op.create_index("ix_monitors_owner_id_id", "monitors", ["owner_id", "id"])
    op.create_index("ix_monitors_due", "monitors", ["next_run_at"], postgresql_where=sa.text("status = 'active'"))

    op.create_table(
        "monitor_checks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("monitor_id", sa.Integer(), sa.ForeignKey("monitors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("changed", sa.Boolean(), nullable=False),
        sa.Column("triggered", sa.Boolean(), nullable=False),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("change_ratio", sa.Float(), nullable=True),
        sa.Column("content_hash", sa.String(64), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("notified", sa.Boolean(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", _TS(), server_default=_NOW, nullable=False),
    )
    op.create_index("ix_monitor_checks_monitor_id_id", "monitor_checks", ["monitor_id", "id"])

    op.create_table(
        "goal_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("goal_id", sa.Integer(), sa.ForeignKey("proactive_goals.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("progress", sa.Integer(), nullable=True),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("created_at", _TS(), server_default=_NOW, nullable=False),
    )
    op.create_index("ix_goal_events_goal_id_id", "goal_events", ["goal_id", "id"])

    op.create_table(
        "notification_preferences",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("in_app_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("min_severity", sa.String(10), nullable=False, server_default="info"),
        sa.Column("muted_kinds", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="UTC"),
        sa.Column("quiet_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("quiet_start_minute", sa.Integer(), nullable=False, server_default=sa.text("1320")),
        sa.Column("quiet_end_minute", sa.Integer(), nullable=False, server_default=sa.text("420")),
        sa.Column("critical_bypass_quiet", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("max_per_hour", sa.Integer(), nullable=False, server_default=sa.text("20")),
        sa.Column("updated_at", _TS(), server_default=_NOW, nullable=False),
    )

    op.create_table(
        "held_notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("resource_type", sa.String(48), nullable=True),
        sa.Column("resource_id", sa.Integer(), nullable=True),
        sa.Column("release_at", _TS(), nullable=False),
        sa.Column("created_at", _TS(), server_default=_NOW, nullable=False),
    )
    op.create_index("ix_held_notifications_release", "held_notifications", ["release_at"])


def downgrade() -> None:
    for table in ("held_notifications", "notification_preferences", "goal_events", "monitor_checks", "monitors", "proactive_goals"):
        op.drop_table(table)

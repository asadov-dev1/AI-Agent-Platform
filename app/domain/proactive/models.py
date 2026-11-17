"""Proactive intelligence: monitors, goals and notification preferences.

PostgreSQL is the only source of truth. ``next_run_at`` is the durable
schedule cursor for both monitors and goals; Beat only wakes the
dispatchers, which lock due rows with SKIP LOCKED.
"""
import enum
from datetime import datetime

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class ScheduleState(str, enum.Enum):
    active = "active"
    paused = "paused"
    cancelled = "cancelled"
    completed = "completed"  # goals only


def _ts(**kw):
    return mapped_column(DateTime(timezone=True), **kw)


class Monitor(Base):
    """Watches a public web page, a JSON API endpoint or a research query."""

    __tablename__ = "monitors"
    __table_args__ = (
        CheckConstraint("kind IN ('web','api','research')", name="ck_monitors_kind"),
        CheckConstraint("status IN ('active','paused','cancelled')", name="ck_monitors_status"),
        CheckConstraint("interval_minutes >= 5", name="ck_monitors_interval"),
        Index("ix_monitors_owner_id_id", "owner_id", "id"),
        Index("ix_monitors_due", "next_run_at", postgresql_where=text("status = 'active'")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    goal_id: Mapped[int | None] = mapped_column(
        ForeignKey("proactive_goals.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    target: Mapped[str] = mapped_column(Text, nullable=False)  # https URL or research query
    # Validated by app.schemas.proactive.MonitorConfig.
    config: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    interval_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="active", server_default="active")
    # Named workflow event emitted when a trigger fires (event-driven automation).
    trigger_event: Mapped[str | None] = mapped_column(String(64), nullable=True)
    next_run_at: Mapped[datetime | None] = _ts(nullable=True)
    last_checked_at: Mapped[datetime | None] = _ts(nullable=True)
    last_changed_at: Mapped[datetime | None] = _ts(nullable=True)
    last_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Research monitors: {url: {"title", "first_seen"}} -- the tracked source set.
    sources: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    check_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = _ts(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = _ts(server_default=func.now(), onupdate=func.now(), nullable=False)


class MonitorCheck(Base):
    __tablename__ = "monitor_checks"
    __table_args__ = (Index("ix_monitor_checks_monitor_id_id", "monitor_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    monitor_id: Mapped[int] = mapped_column(ForeignKey("monitors.id", ondelete="CASCADE"), nullable=False)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    changed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    triggered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    severity: Mapped[str] = mapped_column(String(10), nullable=False, default="info")
    change_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    notified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = _ts(server_default=func.now(), nullable=False)


class ProactiveGoal(Base):
    """A user-defined goal that can re-run on a cadence (as an autonomous
    goal run, which keeps the existing plan-approval gate) and tracks progress."""

    __tablename__ = "proactive_goals"
    # Fetch server-set created_at/updated_at on flush (RETURNING) so responses
    # and optimistic-concurrency checks never lazy-load them.
    __mapper_args__ = {"eager_defaults": True}
    __table_args__ = (
        CheckConstraint("status IN ('active','paused','cancelled','completed')", name="ck_pgoals_status"),
        CheckConstraint("importance BETWEEN 1 AND 5", name="ck_pgoals_importance"),
        CheckConstraint("progress BETWEEN 0 AND 100", name="ck_pgoals_progress"),
        CheckConstraint("interval_minutes IS NULL OR interval_minutes >= 15", name="ck_pgoals_interval"),
        Index("ix_pgoals_owner_id_id", "owner_id", "id"),
        Index("ix_pgoals_due", "next_run_at", postgresql_where=text("status = 'active' AND next_run_at IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # The instruction each recurring run executes; None = tracking only.
    run_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    importance: Mapped[int] = mapped_column(Integer, nullable=False, default=3, server_default=text("3"))
    deadline_at: Mapped[datetime | None] = _ts(nullable=True)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="active", server_default="active")
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    # [{"title": str, "done": bool}] -- when present, progress derives from it.
    milestones: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    interval_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    next_run_at: Mapped[datetime | None] = _ts(nullable=True)
    last_run_at: Mapped[datetime | None] = _ts(nullable=True)
    last_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="SET NULL"), nullable=True
    )
    # Set once the terminal state of ``last_run_id`` has been recorded.
    last_run_synced: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    run_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    created_at: Mapped[datetime] = _ts(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = _ts(server_default=func.now(), onupdate=func.now(), nullable=False)


class GoalEvent(Base):
    """Execution / progress history of a goal."""

    __tablename__ = "goal_events"
    __table_args__ = (Index("ix_goal_events_goal_id_id", "goal_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    goal_id: Mapped[int] = mapped_column(ForeignKey("proactive_goals.id", ondelete="CASCADE"), nullable=False)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    progress: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = _ts(server_default=func.now(), nullable=False)


class NotificationPreference(Base):
    __tablename__ = "notification_preferences"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    in_app_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    min_severity: Mapped[str] = mapped_column(String(10), nullable=False, default="info", server_default="info")
    muted_kinds: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC", server_default="UTC")
    quiet_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    quiet_start_minute: Mapped[int] = mapped_column(Integer, nullable=False, default=1320, server_default=text("1320"))
    quiet_end_minute: Mapped[int] = mapped_column(Integer, nullable=False, default=420, server_default=text("420"))
    critical_bypass_quiet: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("true"))
    max_per_hour: Mapped[int] = mapped_column(Integer, nullable=False, default=20, server_default=text("20"))
    # Email channel. Mail goes only to a verified address, only for
    # notifications that already passed the gate above (quiet hours, mutes,
    # cap), and only at or above email_min_severity.
    email_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    email_min_severity: Mapped[str] = mapped_column(String(10), nullable=False, default="warning", server_default="warning")
    email_address: Mapped[str | None] = mapped_column(String(254), nullable=True)
    email_verified_at: Mapped[datetime | None] = _ts(nullable=True)
    email_code_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    email_code_expires_at: Mapped[datetime | None] = _ts(nullable=True)
    email_code_sent_at: Mapped[datetime | None] = _ts(nullable=True)
    email_code_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    updated_at: Mapped[datetime] = _ts(server_default=func.now(), onupdate=func.now(), nullable=False)


    @property
    def email_verified(self) -> bool:
        return self.email_address is not None and self.email_verified_at is not None


class HeldNotification(Base):
    """A proactive notification deferred by quiet hours or the hourly cap;
    released by Beat once ``release_at`` has passed."""

    __tablename__ = "held_notifications"
    __table_args__ = (Index("ix_held_notifications_release", "release_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    severity: Mapped[str] = mapped_column(String(10), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    resource_type: Mapped[str | None] = mapped_column(String(48), nullable=True)
    resource_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    release_at: Mapped[datetime] = _ts(nullable=False)
    created_at: Mapped[datetime] = _ts(server_default=func.now(), nullable=False)

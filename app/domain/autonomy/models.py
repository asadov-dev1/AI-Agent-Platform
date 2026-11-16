import enum
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class AutonomyStatus(str, enum.Enum):
    active = "active"        # the reconciler advances it
    paused = "paused"        # owner pause, or the project budget was reached
    blocked = "blocked"      # a milestone failed for good; the owner decides
    completed = "completed"
    cancelled = "cancelled"


LIVE_AUTONOMY_STATUSES = (AutonomyStatus.active.value, AutonomyStatus.paused.value, AutonomyStatus.blocked.value)
MAX_CHECKPOINTS = 200


class AutonomousProject(Base):
    """A long-running objective broken into milestones, each executed as a
    goal run through the existing planner/executor/critic/approval stack.

    This row is the durable truth of the project: milestone states,
    dependencies, per-milestone run ids, spend and an append-only
    checkpoint log. Nothing lives only in memory or Redis -- a restarted
    worker or beat simply re-reads it (AutonomyService.advance is
    idempotent) and carries on from the recorded state.
    """

    __tablename__ = "autonomous_projects"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active','paused','blocked','completed','cancelled')",
            name="ck_autonomous_projects_status",
        ),
        Index("ix_autonomous_projects_owner_id_id", "owner_id", "id"),
        Index("ix_autonomous_projects_status_updated", "status", "updated_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=AutonomyStatus.active.value)
    # [{id, title, goal, depends_on, requires_approval, status, run_id,
    #   attempts, summary, error, tokens, cost_usd, reserved_tokens, ...}]
    milestones: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # Append-only (bounded) log: {at, kind, milestone, run_id, note, ...}.
    checkpoints: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # Project-wide ceilings {max_tokens, max_cost_usd}; per-run goal budgets
    # are carved out of what remains.
    budget: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # {require_plan_approval, verify_output, critic_model} for milestone runs.
    config: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    cost_usd: Mapped[str] = mapped_column(
        String(32), nullable=False, default="0.000000", server_default="0.000000"
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

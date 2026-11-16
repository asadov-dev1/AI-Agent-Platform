import enum
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class RunStatus(str, enum.Enum):
    queued = "queued"
    running = "running"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"
    # Parked (no worker holds them): ``planned`` waits for the owner's
    # decision on the generated plan, ``paused`` for an explicit resume.
    planned = "planned"
    paused = "paused"


# A worker owns (or is about to own) the run.
OPEN_RUN_STATUSES = (RunStatus.queued.value, RunStatus.running.value)
PARKED_RUN_STATUSES = (RunStatus.planned.value, RunStatus.paused.value)
# Not finished: the user may still cancel these.
LIVE_RUN_STATUSES = OPEN_RUN_STATUSES + PARKED_RUN_STATUSES


class Workflow(Base):
    """A reusable multi-agent pipeline: a DAG of agent steps.

    ``definition`` is validated by app.schemas.workflows before it is
    stored (bounded step count, known agents, acyclic dependencies).
    ``schedule_interval_minutes`` makes Beat start a run on that cadence;
    ``next_run_at`` is the durable schedule cursor.
    """

    __tablename__ = "workflows"
    __table_args__ = (
        CheckConstraint(
            "schedule_interval_minutes IS NULL OR schedule_interval_minutes >= 5",
            name="ck_workflows_schedule_interval_minutes",
        ),
        CheckConstraint(
            "chain_on IS NULL OR chain_on IN ('completed','failed','any')",
            name="ck_workflows_chain_on",
        ),
        Index("ix_workflows_owner_id_id", "owner_id", "id"),
        # Created by migration b8d2e4f6a1c3; declared here so `alembic check`
        # (the CI migration gate) sees the model and the schema agree.
        Index("ix_workflows_chain_source_id", "chain_source_id"),
        Index("ix_workflows_owner_event", "owner_id", "trigger_event"),
        Index("ux_workflows_webhook_secret_hash", "webhook_secret_hash", unique=True),
        Index(
            "ix_workflows_due",
            "next_run_at",
            postgresql_where=text("is_enabled AND next_run_at IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    definition: Mapped[dict] = mapped_column(JSONB, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    schedule_interval_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schedule_input: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Reusable template flag; webhook trigger (only the SHA-256 of the
    # secret is stored); named-event trigger; chaining (start when
    # ``chain_source_id`` finishes with a matching outcome).
    is_template: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    webhook_secret_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trigger_event: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chain_source_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflows.id", ondelete="SET NULL"), nullable=True
    )
    chain_on: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class WorkflowRun(Base):
    __tablename__ = "workflow_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','completed','failed','cancelled','planned','paused')",
            name="ck_workflow_runs_status",
        ),
        CheckConstraint(
            "trigger IN ('manual','schedule','goal','webhook','event','chain')",
            name="ck_workflow_runs_trigger",
        ),
        CheckConstraint(
            "(trigger = 'goal') = (workflow_id IS NULL)", name="ck_workflow_runs_goal_shape"
        ),
        Index("ix_workflow_runs_project_id", "project_id"),
        Index("ix_workflow_runs_workflow_id_id", "workflow_id", "id"),
        Index("ix_workflow_runs_user_id_id", "user_id", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # NULL for a goal run: its definition comes from the planner, not a
    # stored workflow (trigger='goal' <=> workflow_id IS NULL).
    workflow_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflows.id", ondelete="CASCADE"), nullable=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[int | None] = mapped_column(
        ForeignKey("background_jobs.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=RunStatus.queued.value
    )
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    input: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Snapshot of the definition this run executes, so editing the
    # workflow never changes what an in-flight or historical run did.
    definition: Mapped[dict] = mapped_column(JSONB, nullable=False)
    step_results: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    total_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cost_usd: Mapped[str] = mapped_column(
        String(32), nullable=False, default="0.000000", server_default="0.000000"
    )
    # Goal runs: the user's objective, the project whose memory/context the
    # run shares, the budget {max_tokens, max_duration_seconds,
    # max_revisions}, the wall-clock deadline, and an append-only log of
    # decisions (plan, agent selections, review verdicts, budget stops).
    goal: Mapped[str | None] = mapped_column(Text, nullable=True)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    budget: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decisions: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    # Goal run options: {require_plan_approval, critic_model, max_cost_usd...}.
    config: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Fencing token. Bumped every time the run is (re)queued; the job
    # payload carries the value it was queued with and every worker write
    # is conditional on it, so a stale worker can never modify a newer
    # attempt. ``pause_requested`` asks the running worker to park the run.
    attempt: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    pause_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

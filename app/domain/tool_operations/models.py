import enum
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class OperationStatus(str, enum.Enum):
    # Intent recorded; the side effect has certainly NOT started.
    pending = "pending"
    # The tool was (about to be) called: the side effect may have happened.
    executing = "executing"
    completed = "completed"
    # The tool reported a definite failure; executing again is allowed.
    failed = "failed"
    # Nobody knows whether the side effect happened (the executor was lost,
    # cancelled or timed out mid-call, or the provider's answer never
    # arrived). Never executed again automatically: it needs reconciliation
    # (tool-specific, or the owner's decision through the API).
    uncertain = "uncertain"


TERMINAL_STATUSES = (OperationStatus.completed.value, OperationStatus.uncertain.value)


class ToolOperation(Base):
    """Durable idempotency record of one side-effecting tool call
    (app/tools/idempotency.py).

    ``operation_key`` is derived from the owner, the scope (a workflow run
    or a chat execution), the step, the tool, a digest of the arguments and
    an ordinal -- never from a random value -- so a retried, recovered or
    re-dispatched step computes the same key and finds this row. The raw
    arguments are not stored (only their digest and a redacted summary);
    the result is sealed with an application key. ``attempt`` is the fencing
    token of the scope (run.attempt / execution.recovery_count) that last
    claimed the row; ``executor_attempt`` is the one that actually called
    the tool, so a late answer from that call can still record the truth.
    """

    __tablename__ = "tool_operations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','executing','completed','failed','uncertain')",
            name="ck_tool_operations_status",
        ),
        CheckConstraint(
            "num_nonnulls(execution_id, workflow_run_id) = 1", name="ck_tool_operations_one_scope"
        ),
        Index("ux_tool_operations_operation_key", "operation_key", unique=True),
        Index("ix_tool_operations_user_id_id", "user_id", "id"),
        Index("ix_tool_operations_workflow_run_id", "workflow_run_id"),
        Index("ix_tool_operations_execution_id", "execution_id"),
        Index(
            "ix_tool_operations_user_id_uncertain",
            "user_id",
            postgresql_where=text("status = 'uncertain'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    execution_id: Mapped[int | None] = mapped_column(
        ForeignKey("executions.id", ondelete="CASCADE"), nullable=True
    )
    workflow_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="CASCADE"), nullable=True
    )
    step_key: Mapped[str] = mapped_column(String(120), nullable=False)
    tool_id: Mapped[str] = mapped_column(String(64), nullable=False)
    operation_key: Mapped[str] = mapped_column(String(64), nullable=False)
    arguments_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    side_effect: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_idempotent: Mapped[bool] = mapped_column(nullable=False, default=False, server_default=text("false"))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    executor_attempt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tries: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # Redacted, size-capped view of the arguments for the owner's review.
    summary: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    # Non-secret handle on the external effect (e.g. a sandbox or browser
    # action id) a tool records mid-call, used for reconciliation.
    reference: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    result_sealed: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    resolution: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Original arguments + non-secret call context, sealed (purpose
    # ``tool-operation-arguments``): lets reconciliation run later, e.g. on
    # the owner's request, without keeping the arguments in clear.
    arguments_sealed: Mapped[str | None] = mapped_column(Text, nullable=True)
    # When the current episode became uncertain.
    uncertain_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The episode (``tries``) the owner was last notified about.
    notified_tries: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class DecisionActor(str, enum.Enum):
    owner = "owner"
    reconciliation = "reconciliation"


class DecisionOutcome(str, enum.Enum):
    applied = "applied"
    not_applied = "not_applied"
    unresolved = "unresolved"


FINAL_OUTCOMES = (DecisionOutcome.applied.value, DecisionOutcome.not_applied.value)


class ToolOperationDecision(Base):
    """One decision about an uncertain operation: an owner assertion
    (never ``verified``) or a reconciliation against the external system
    (``verified`` when it established the outcome). Append-only; at most
    one final decision per uncertainty ``episode`` (the operation's
    ``tries`` at the time), enforced by a partial unique index."""

    __tablename__ = "tool_operation_decisions"
    __table_args__ = (
        CheckConstraint("actor IN ('owner','reconciliation')", name="ck_tool_operation_decisions_actor"),
        CheckConstraint("outcome IN ('applied','not_applied','unresolved')",
                        name="ck_tool_operation_decisions_outcome"),
        CheckConstraint("NOT verified OR (actor = 'reconciliation' AND outcome <> 'unresolved')",
                        name="ck_tool_operation_decisions_verified"),
        Index("ix_tool_operation_decisions_operation_id_id", "operation_id", "id"),
        Index("ix_tool_operation_decisions_user_id", "user_id"),
        Index("ux_tool_operation_decisions_final", "operation_id", "episode", unique=True,
              postgresql_where=text("outcome IN ('applied','not_applied')")),
        Index("ux_tool_operation_decisions_request_key", "operation_id", "request_key", unique=True,
              postgresql_where=text("request_key IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    operation_id: Mapped[int] = mapped_column(ForeignKey("tool_operations.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    actor: Mapped[str] = mapped_column(String(16), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    episode: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    request_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

import enum
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class ApprovalStatus(str, enum.Enum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    expired = "expired"


class ToolApproval(Base):
    """A human-in-the-loop decision on one tool call of one execution.

    The worker creates the row and waits; only the execution's owner can
    decide it. A decision is a single compare-and-set from ``pending``,
    so it can be made exactly once.
    """

    __tablename__ = "tool_approvals"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','approved','rejected','expired')",
            name="ck_tool_approvals_status",
        ),
        Index("ix_tool_approvals_user_id_id", "user_id", "id"),
        Index("ix_tool_approvals_execution_id", "execution_id"),
        Index("ix_tool_approvals_workflow_run_id", "workflow_run_id"),
        CheckConstraint(
            "num_nonnulls(execution_id, workflow_run_id) = 1", name="ck_tool_approvals_one_scope"
        ),
        Index(
            "ix_tool_approvals_user_id_pending",
            "user_id",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Exactly one scope: a chat execution, or an (unattended) workflow run.
    execution_id: Mapped[int | None] = mapped_column(
        ForeignKey("executions.id", ondelete="CASCADE"), nullable=True
    )
    workflow_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="CASCADE", name="fk_tool_approvals_workflow_run_id"),
        nullable=True,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    tool_id: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    arguments: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ApprovalStatus.pending.value
    )
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

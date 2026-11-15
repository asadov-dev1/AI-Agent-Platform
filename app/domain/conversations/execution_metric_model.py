from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class ExecutionMetric(Base):
    """One row per terminal task outcome (Master Spec Sec. 44, 47:
    success rate, latency, retry rate, model usage, agent usage).

    Recorded once per message at the point it reaches a terminal
    status (completed/failed) -- never on intermediate retry attempts,
    matching the same idempotency-guard discipline as
    complete_pending/fail_pending. This is real, queryable data via
    plain SQL aggregation, not a metrics-server dependency: there is
    no dashboard/alerting consumer yet to justify standing up a
    Prometheus-style stack, but the data itself is genuinely collected
    and genuinely queryable right now.
    """

    __tablename__ = "execution_metrics"
    __table_args__ = (
        CheckConstraint("status IN ('completed','failed')", name="ck_execution_metrics_status"),
        Index("ix_execution_metrics_status_created", "status", "created_at"),
        Index("ix_execution_metrics_model", "model"),
        Index("ix_execution_metrics_agent_id", "agent_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

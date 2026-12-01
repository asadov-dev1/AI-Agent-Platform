from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class UsageRecord(Base):
    """One accounting row per completed assistant message.

    Written only by the worker after an execution completes (see
    app/workers/tasks.py); there is no client-facing write path. Token
    counts come from the provider response and cost from server-side
    pricing (app/services/usage_service.py).
    """

    __tablename__ = "usage_records"
    __table_args__ = (
        # Quota checks sum one user's usage over the current month.
        Index("ix_usage_records_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    # Who owns this usage
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    # What conversation/message this usage is tied to. message_id is
    # unique: the worker records usage exactly once per completed message.
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    message_id: Mapped[int | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"), nullable=True, index=True, unique=True
    )

    # Which model was used
    model_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    # Token counts
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Cost in USD, stored as a decimal string to avoid floating point drift;
    # aggregated with an explicit CAST to NUMERIC (usage_repository.py).
    cost_usd: Mapped[str] = mapped_column(String(32), nullable=False, default="0.000000")

    # Optional request metadata (e.g. request_id, tool calls). The database
    # column is named ``metadata``; the Python attribute cannot be, because
    # ``metadata`` is reserved on every SQLAlchemy declarative class (it is
    # the MetaData registry), hence the explicit column-name mapping.
    record_metadata: Mapped[dict] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    # Relationships
    user = relationship("User")
    conversation = relationship("Conversation")
    message = relationship("Message")

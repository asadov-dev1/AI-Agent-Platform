import enum
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class MessageRole(str, enum.Enum):
    user = "user"
    assistant = "assistant"
    system = "system"


class MessageStatus(str, enum.Enum):
    pending = "pending"
    completed = "completed"
    failed = "failed"


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        # Serves keyset-paginated "my conversations, newest first"
        # (WHERE user_id = ? AND id < ? ORDER BY id DESC LIMIT n) with an
        # index range scan and no sort. Its leading column also covers
        # every lookup the old single-column user_id index served
        # (ownership checks, ON DELETE CASCADE), so that index is gone.
        Index("ix_conversations_user_id_id", "user_id", "id"),
        Index("ix_conversations_project_id_created_at", "project_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    user = relationship("User", back_populates="conversations")
    project = relationship("Project", back_populates="conversations")
    messages = relationship(
        "Message",
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="Message.created_at",
    )


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(
            "role IN ('user','assistant','system')", name="ck_messages_role"
        ),
        CheckConstraint(
            "status IN ('pending','completed','failed')", name="ck_messages_status"
        ),
        Index("ix_messages_conversation_created", "conversation_id", "created_at", "id"),
        # Partial index: only indexes the (small, transient) subset of
        # rows in 'pending' status, supporting an efficient future
        # recovery-job query ("pending messages older than N minutes")
        # without the cost of indexing every row's updated_at.
        Index(
            "ix_messages_pending_updated_at",
            "updated_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=MessageStatus.completed.value
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Tracks the last status transition (pending -> completed/failed), not
    # just row creation. This is what a future stuck-message recovery job
    # (see reliability requirements: no message may stay pending forever
    # without a documented recovery mechanism) would query against --
    # e.g. "find pending messages whose updated_at is older than N
    # minutes". onupdate=func.now() applies automatically on any UPDATE
    # that doesn't explicitly set this column, including the Core
    # update() statements in complete_pending()/fail_pending() below.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    # Which agent (from app.agents.registry) was selected to handle this
    # message -- set on the pending assistant placeholder by
    # AgentSelector at send-time, read by the Celery worker to pick the
    # correct system prompt. Nullable because user-role messages don't
    # have a selected agent, and pre-existing assistant rows from before
    # this column existed have none (get_agent_by_id falls back to the
    # default general agent for None).
    selected_agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Which model (Adaptive Model Router, based on TaskAnalysis.complexity)
    # was selected for this message's execution -- set by ChatService at
    # send-time, read by the Celery worker and passed to LLMClient.complete()
    # as a per-call override. Nullable for the same reasons as
    # selected_agent_id above.
    selected_model: Mapped[str | None] = mapped_column(String(128), nullable=True)

    conversation = relationship("Conversation", back_populates="messages")
    execution = relationship("Execution", back_populates="message", uselist=False)


class Execution(Base):
    __tablename__ = "executions"

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','running','completed','failed','cancelled')",
            name="ck_executions_status",
        ),
        # Partial index over the (small, transient) set of open executions:
        # the stale-execution reaper scans only these rows, never the
        # ever-growing completed/failed history.
        Index(
            "ix_executions_open_heartbeat",
            "status",
            "heartbeat_at",
            postgresql_where=text("status IN ('pending','running')"),
        ),
        # Execution history, newest first: "my executions" and "this
        # conversation's executions" (the latter is also what a live SSE
        # stream polls to discover executions to follow). Both are keyset
        # range scans on id with no sort.
        Index("ix_executions_user_id_id", "user_id", "id"),
        Index("ix_executions_conversation_id_id", "conversation_id", "id"),
        # Event-retention work queues (app/services/execution_event_retention.py):
        # terminal executions whose events were not yet compacted / archived,
        # oldest first. Rows leave each index once processed, so both stay
        # proportional to the retention backlog, not to all history.
        Index(
            "ix_executions_events_compaction_due",
            "completed_at",
            postgresql_where=text(
                "status IN ('completed','failed','cancelled') AND events_compacted_at IS NULL"
            ),
        ),
        Index(
            "ix_executions_events_archive_due",
            "completed_at",
            postgresql_where=text(
                "status IN ('completed','failed','cancelled') AND events_archived_at IS NULL"
            ),
        ),
    )

    id: Mapped[int] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    selected_agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    selected_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Lease clock, always written with the DATABASE clock (func.now()) so
    # worker/host clock skew cannot make a live execution look stale. Set
    # when a worker claims the execution, refreshed by that worker's
    # heartbeat while it runs, and reset when the claim is released or the
    # reaper re-queues it. NULL only for rows that were never claimed (or
    # that predate this column); the reaper then falls back to
    # started_at / created_at.
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # How many times the stale-execution reaper re-queued this execution.
    # It is both the crash-recovery retry budget and the lease fencing
    # token: a worker heartbeats with the value it claimed under, so a
    # worker whose execution was re-queued underneath it sees the mismatch
    # and stops (see app/workers/execution_recovery.py).
    recovery_count: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default="0"
    )

    # Event retention markers (app/services/execution_event_retention.py),
    # set in the same transaction that compacted / archived the events.
    # events_archived_at set means the execution's events were moved to
    # execution_events_archive; readers union both tables either way.
    events_compacted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    events_archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    message = relationship("Message", back_populates="execution", uselist=False)


class ExecutionEvent(Base):
    __tablename__ = "execution_events"

    __table_args__ = (
        CheckConstraint(
            "event_type IN ('execution_queued','agent_selected','execution_started','execution_completed','execution_failed','execution_contribution','tool_started','tool_completed','tool_failed','message_update','execution_cancelled','approval_requested','approval_resolved','memory_recalled','model_fallback','reply_delta','agent_started')",
            name="ck_execution_events_event_type",
        ),
        UniqueConstraint("execution_id", "sequence", name="uq_execution_events_execution_id_sequence"),
    )

    event_id: Mapped[int] = mapped_column(primary_key=True)
    execution_id: Mapped[int] = mapped_column(
        ForeignKey("executions.id", ondelete="CASCADE"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ExecutionEventArchive(Base):
    """Cold storage for the events of long-finished executions.

    Same rows as ``execution_events`` (event_id, sequence and created_at
    are kept verbatim), moved here one whole execution at a time by
    app/services/execution_event_retention.py. It is not a second event
    system: nothing writes here except that move, and every reader of an
    execution's event log (ExecutionEventRepository) reads the union of
    both tables, so archived history looks exactly as it did before.

    No event_type CHECK: rows only arrive from execution_events, which
    enforces it, and repeating it would make every new event type a
    two-table migration.
    """

    __tablename__ = "execution_events_archive"

    __table_args__ = (
        UniqueConstraint(
            "execution_id", "sequence", name="uq_execution_events_archive_execution_id_sequence"
        ),
    )

    event_id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    execution_id: Mapped[int] = mapped_column(
        ForeignKey("executions.id", ondelete="CASCADE"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    archived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Outbox(Base):
    __tablename__ = "outbox"

    __table_args__ = (
        Index(
            "uq_outbox_message_id_status",
            "message_id",
            "status",
            unique=True,
            postgresql_where=text("message_id IS NOT NULL"),
        ),
        Index(
            "uq_outbox_sandbox_id_status",
            "sandbox_id",
            "status",
            unique=True,
            postgresql_where=text("sandbox_id IS NOT NULL"),
        ),
        Index(
            "uq_outbox_job_id_status",
            "job_id",
            "status",
            unique=True,
            postgresql_where=text("job_id IS NOT NULL"),
        ),
        # The poller's hot query is "oldest pending rows first".
        Index("ix_outbox_status_created_at", "status", "created_at"),
        CheckConstraint(
            "num_nonnulls(message_id, sandbox_id, job_id) = 1",
            name="ck_outbox_one_task_ref",
        ),
    )

    outbox_id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int | None] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=True
    )
    sandbox_id: Mapped[int | None] = mapped_column(
        ForeignKey("sandboxes.id", ondelete="CASCADE"), nullable=True
    )
    job_id: Mapped[int | None] = mapped_column(
        ForeignKey("background_jobs.id", ondelete="CASCADE"), nullable=True
    )
    task_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="pending")
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # Incremented atomically every time the poller claims this row. It is
    # diagnostic only: broker failures are retried indefinitely because
    # they are almost always transient and the outbox row is the durable
    # record that the work still exists. Invalid payloads are terminal
    # and never reach the retry path.
    attempts: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

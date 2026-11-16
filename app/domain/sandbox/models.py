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
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base


class SandboxStatus(str, enum.Enum):
    queued = "queued"
    starting = "starting"
    running = "running"
    completed = "completed"
    failed = "failed"
    timed_out = "timed_out"
    terminated = "terminated"


class SandboxRuntime(str, enum.Enum):
    python = "python"
    node = "node"
    # Dedicated browser runtime (app/workers/browser_support.py). Never
    # accepted from the public sandbox API (its schema pins python|node).
    browser = "browser"


class Sandbox(Base):
    __tablename__ = "sandboxes"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','starting','running','completed','failed','timed_out','terminated')",
            name="ck_sandboxes_status",
        ),
        CheckConstraint(
            "runtime IN ('python','node','browser')",
            name="ck_sandboxes_runtime",
        ),
        Index("ix_sandboxes_project_id_created_at", "project_id", "created_at"),
        Index("ix_sandboxes_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=SandboxStatus.queued.value)
    runtime: Mapped[str] = mapped_column(String(16), nullable=False)
    command: Mapped[str] = mapped_column(Text, nullable=False)
    files: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    environment: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    stdout: Mapped[str | None] = mapped_column(Text, nullable=True)
    stderr: Mapped[str | None] = mapped_column(Text, nullable=True)
    exit_code: Mapped[int | None] = mapped_column(nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Resource limits (enforced by sandbox runtime)
    cpu_limit: Mapped[float | None] = mapped_column(nullable=True)  # CPU cores
    memory_limit_mb: Mapped[int | None] = mapped_column(nullable=True)  # MB
    timeout_seconds: Mapped[int] = mapped_column(default=30, nullable=False)
    max_output_bytes: Mapped[int] = mapped_column(default=1024 * 1024, nullable=False)  # 1MB default


class SandboxEvent(Base):
    __tablename__ = "sandbox_events"
    __table_args__ = (
        CheckConstraint(
            "event_type IN ('sandbox_queued','sandbox_starting','sandbox_started','sandbox_completed','sandbox_failed','sandbox_timed_out','sandbox_terminated')",
            name="ck_sandbox_events_event_type",
        ),
        UniqueConstraint("sandbox_id", "sequence", name="uq_sandbox_events_sandbox_id_sequence"),
    )

    event_id: Mapped[int] = mapped_column(primary_key=True)
    sandbox_id: Mapped[int] = mapped_column(
        ForeignKey("sandboxes.id", ondelete="CASCADE"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
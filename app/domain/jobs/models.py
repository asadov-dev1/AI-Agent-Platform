import enum
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class JobStatus(str, enum.Enum):
    queued = "queued"
    running = "running"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


OPEN_JOB_STATUSES = (JobStatus.queued.value, JobStatus.running.value)


class BackgroundJob(Base):
    """One unit of background work that is not a chat message or a
    sandbox run: file processing, a workflow run, an evaluation run.

    Dispatched through the transactional outbox exactly like chat and
    sandbox work (``outbox.job_id``), and executed by
    ``app.workers.tasks.process_job``. The job row owns the lifecycle
    state; the domain row it works on (file, workflow_run, ...) is named
    by ``payload`` and updated by the job's handler.
    """

    __tablename__ = "background_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','completed','failed','cancelled')",
            name="ck_background_jobs_status",
        ),
        Index("ix_background_jobs_user_id_id", "user_id", "id"),
        # The stale-job reaper scans only open jobs.
        Index(
            "ix_background_jobs_open_heartbeat",
            "status",
            "heartbeat_at",
            postgresql_where=text("status IN ('queued','running')"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    job_type: Mapped[str] = mapped_column(String(48), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=JobStatus.queued.value
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    payload: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Lease clock (database time), refreshed while a worker runs the job.
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

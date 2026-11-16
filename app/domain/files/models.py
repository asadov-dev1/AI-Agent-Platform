import enum
from datetime import datetime

from sqlalchemy import (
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
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class FileStatus(str, enum.Enum):
    uploaded = "uploaded"
    processing = "processing"
    ready = "ready"
    failed = "failed"


class ProjectFile(Base):
    """A file uploaded into a project.

    The bytes live in file storage under ``storage_key`` (a server-
    generated opaque key, never derived from the client's filename).
    ``extracted_text`` holds the bounded text the processing job pulled
    out of it, which is what agents and tools read.
    """

    __tablename__ = "project_files"
    __table_args__ = (
        CheckConstraint(
            "status IN ('uploaded','processing','ready','failed')",
            name="ck_project_files_status",
        ),
        CheckConstraint("size_bytes >= 0", name="ck_project_files_size_bytes"),
        Index("ix_project_files_project_id_id", "project_id", "id"),
        Index(
            "uq_project_files_user_upload_key", "user_id", "upload_key",
            unique=True, postgresql_where=text("upload_key IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(127), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    # Client-generated idempotency key: a retried upload with the same key
    # returns this row instead of creating a duplicate.
    upload_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=FileStatus.uploaded.value
    )
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class MessageAttachment(Base):
    """Links a user message to a project file attached to it."""

    __tablename__ = "message_attachments"
    __table_args__ = (Index("ix_message_attachments_file_id", "file_id"),)

    message_id: Mapped[int] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    file_id: Mapped[int] = mapped_column(
        ForeignKey("project_files.id", ondelete="CASCADE"), primary_key=True
    )

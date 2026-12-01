import enum
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.domain.memory.models import EMBEDDING_DIMENSIONS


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
    # Knowledge-base index: how many searchable chunks the file has and
    # how many of them carry an embedding (the rest are full-text only).
    chunk_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    embedded_chunks: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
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


CHUNK_FTS = "to_tsvector('simple', content)"


class ProjectFileChunk(Base):
    """One searchable passage of a project file's extracted text.

    ``project_id`` is denormalised from the file so every retrieval is a
    single-table filter on the project; it always equals the file's
    project (both are set by the indexing job from the file row).
    """

    __tablename__ = "project_file_chunks"
    __table_args__ = (
        Index("ix_project_file_chunks_file_id", "file_id", "chunk_index", unique=True),
        Index("ix_project_file_chunks_project_id", "project_id"),
        Index("ix_project_file_chunks_search_tsv", "search_tsv", postgresql_using="gin"),
        Index(
            "ix_project_file_chunks_embedding_hnsw", "embedding", postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(
        ForeignKey("project_files.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(EMBEDDING_DIMENSIONS), nullable=True
    )
    embedding_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    search_tsv: Mapped[str] = mapped_column(TSVECTOR, Computed(CHUNK_FTS, persisted=True))

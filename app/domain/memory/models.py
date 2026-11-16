from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

# The embedding column has a fixed width because a pgvector index needs
# one. It must equal settings.embedding_dimensions (checked at startup);
# changing it is a schema migration plus a re-embedding of every row.
EMBEDDING_DIMENSIONS = 1536

MEMORY_KINDS = ("fact", "preference", "note", "summary")
MEMORY_SOURCES = ("user", "agent")


class Memory(Base):
    """One long-term memory belonging to a user.

    ``project_id`` NULL means the memory applies everywhere for that
    user; otherwise it is recalled only inside that project. Retrieval is
    hybrid: cosine similarity over ``embedding`` when one exists, and
    PostgreSQL full-text search over ``content_tsv`` otherwise (a memory
    saved while the embedding provider was unavailable is still
    findable).
    """

    __tablename__ = "memories"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('fact','preference','note','summary')", name="ck_memories_kind"
        ),
        CheckConstraint("source IN ('user','agent')", name="ck_memories_source"),
        Index("ix_memories_user_id_id", "user_id", "id"),
        Index("ix_memories_user_id_content_hash", "user_id", "content_hash"),
        Index("ix_memories_project_id", "project_id"),
        Index("ix_memories_content_tsv", "content_tsv", postgresql_using="gin"),
        Index(
            "ix_memories_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False, default="note")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="user")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(EMBEDDING_DIMENSIONS), nullable=True
    )
    embedding_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    content_tsv: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple', content)", persisted=True)
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_accessed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

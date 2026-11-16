from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

# The embedding column has a fixed width because a pgvector index needs
# one. It must equal settings.embedding_dimensions (checked at startup);
# changing it is a schema migration plus a re-embedding of every row.
EMBEDDING_DIMENSIONS = 1536

MEMORY_KINDS = ("fact", "preference", "note", "summary", "decision", "episode")
MEMORY_SOURCES = ("user", "agent")
# Where a memory is recalled: everywhere for the user, inside one project,
# inside every project of one workspace, or only for one agent.
MEMORY_SCOPES = ("user", "project", "workspace", "agent")
# short_term expires on its own; episodic = what happened (runs, sessions);
# semantic = stable knowledge; long_term = durable default.
MEMORY_TIERS = ("short_term", "long_term", "episodic", "semantic")
MEMORY_STATUSES = ("active", "superseded", "archived")
# stated = the user said it or a verified source supports it; inferred =
# an agent concluded it; uncertain = a claim without adequate support.
# Only an explicit user action moves a memory up to ``stated``.
MEMORY_CERTAINTIES = ("stated", "inferred", "uncertain")
MEMORY_SOURCE_TYPES = (
    "manual", "conversation", "message", "goal_run", "research", "code_project", "file", "agent",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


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
        CheckConstraint(_in("kind", MEMORY_KINDS), name="ck_memories_kind"),
        CheckConstraint("source IN ('user','agent')", name="ck_memories_source"),
        CheckConstraint(_in("scope", MEMORY_SCOPES), name="ck_memories_scope"),
        CheckConstraint(_in("tier", MEMORY_TIERS), name="ck_memories_tier"),
        CheckConstraint(_in("status", MEMORY_STATUSES), name="ck_memories_status"),
        CheckConstraint(_in("certainty", MEMORY_CERTAINTIES), name="ck_memories_certainty"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_memories_confidence"),
        # A scope names exactly the thing it is scoped to.
        CheckConstraint(
            "(scope <> 'workspace' OR workspace_id IS NOT NULL) "
            "AND (scope <> 'agent' OR agent_id IS NOT NULL) "
            "AND (scope <> 'project' OR project_id IS NOT NULL)",
            name="ck_memories_scope_target",
        ),
        Index("ix_memories_user_status_scope", "user_id", "status", "scope"),
        Index("ix_memories_workspace_id", "workspace_id"),
        Index(
            "ix_memories_expires_at", "expires_at", postgresql_where=text("expires_at IS NOT NULL")
        ),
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
    workspace_id: Mapped[int | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=True
    )
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scope: Mapped[str] = mapped_column(
        String(16), nullable=False, default="user", server_default="user"
    )
    tier: Mapped[str] = mapped_column(
        String(16), nullable=False, default="long_term", server_default="long_term"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    certainty: Mapped[str] = mapped_column(
        String(16), nullable=False, default="stated", server_default="stated"
    )
    confidence: Mapped[float] = mapped_column(
        Float, nullable=False, default=1.0, server_default="1.0"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    superseded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("memories.id", ondelete="SET NULL"), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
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


class MemoryVersion(Base):
    """The content a memory had before each edit. Editing never loses
    history: a version row is written first, then the memory changes."""

    __tablename__ = "memory_versions"
    __table_args__ = (
        UniqueConstraint("memory_id", "version", name="uq_memory_versions_memory_version"),
        Index("ix_memory_versions_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    memory_id: Mapped[int] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    certainty: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    change_reason: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    changed_by: Mapped[str] = mapped_column(String(16), nullable=False, default="user")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class MemorySource(Base):
    """Provenance: where a memory came from (a conversation, a research
    session, a goal run, a repository, a file, or the user typing it)."""

    __tablename__ = "memory_sources"
    __table_args__ = (
        CheckConstraint(_in("source_type", MEMORY_SOURCE_TYPES), name="ck_memory_sources_type"),
        Index("ix_memory_sources_memory_id", "memory_id"),
        Index("ix_memory_sources_user_type_id", "user_id", "source_type", "source_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    memory_id: Mapped[int] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    source_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class MemoryConflict(Base):
    """Two active memories that appear to contradict each other. Detection
    only flags; the user (or an explicit action) decides which one stands.
    ``memory_id < other_memory_id`` so a pair is stored once."""

    __tablename__ = "memory_conflicts"
    __table_args__ = (
        CheckConstraint("memory_id < other_memory_id", name="ck_memory_conflicts_order"),
        CheckConstraint(
            "status IN ('open','resolved','dismissed')", name="ck_memory_conflicts_status"
        ),
        UniqueConstraint("memory_id", "other_memory_id", name="uq_memory_conflicts_pair"),
        Index("ix_memory_conflicts_user_status", "user_id", "status"),
        Index("ix_memory_conflicts_other", "other_memory_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    memory_id: Mapped[int] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), nullable=False
    )
    other_memory_id: Mapped[int] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MemorySettings(Base):
    """Per-user memory controls: master switch, automatic extraction from
    finished work, and retention."""

    __tablename__ = "memory_settings"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    auto_extract: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    short_term_ttl_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # NULL = keep episodic memories until the user deletes them.
    episodic_retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

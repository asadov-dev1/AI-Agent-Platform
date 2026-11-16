from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.domain.memory.models import EMBEDDING_DIMENSIONS

PROJECT_STATUSES = ("cloning", "ready", "failed")
INDEX_STATUSES = ("none", "indexing", "ready", "failed")
TASK_STATUSES = ("draft", "running", "ready", "failed", "published", "discarded")
LIVE_TASK_STATUSES = ("draft", "running", "ready")
REVIEW_VERDICTS = ("clean", "attention", "blocked")
CHUNK_FTS = "to_tsvector('simple', coalesce(path,'') || ' ' || content)"


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class GitConnection(Base):
    """A user's git-provider account. The token is stored encrypted and is
    never returned by any API; only its last four characters are."""

    __tablename__ = "code_connections"
    __table_args__ = (
        UniqueConstraint("owner_id", "host", "account_login", name="uq_code_connections_owner_host_account"),
        CheckConstraint("provider IN ('github','gitlab')", name="ck_code_connections_provider"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    account_login: Mapped[str] = mapped_column(String(100), nullable=False)
    token_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    token_hint: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = _ts()
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CodeProject(Base):
    """A repository connected to a platform project: one main checkout plus
    its code index. Coding tasks work in separate worktrees."""

    __tablename__ = "code_projects"
    __table_args__ = (
        UniqueConstraint("owner_id", "host", "repo_path", name="uq_code_projects_owner_repo"),
        CheckConstraint("status IN ('cloning','ready','failed')", name="ck_code_projects_status"),
        CheckConstraint("index_status IN ('none','indexing','ready','failed')", name="ck_code_projects_index_status"),
        Index("ix_code_projects_owner_id_id", "owner_id", "id"),
        Index("ix_code_projects_project_id", "project_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    connection_id: Mapped[int | None] = mapped_column(
        ForeignKey("code_connections.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    repo_path: Mapped[str] = mapped_column(String(400), nullable=False)
    default_branch: Mapped[str] = mapped_column(String(120), nullable=False, default="main")
    can_push: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="cloning")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    base_commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    index_status: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    index_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    indexed_commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    file_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    symbol_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    embedded_chunks: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    architecture: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CodeFile(Base):
    __tablename__ = "code_files"
    __table_args__ = (
        UniqueConstraint("code_project_id", "path", name="uq_code_files_project_path"),
        Index("ix_code_files_project_language", "code_project_id", "language"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code_project_id: Mapped[int] = mapped_column(ForeignKey("code_projects.id", ondelete="CASCADE"), nullable=False)
    path: Mapped[str] = mapped_column(String(400), nullable=False)
    language: Mapped[str | None] = mapped_column(String(24), nullable=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    line_count: Mapped[int] = mapped_column(Integer, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    syntax_error: Mapped[str | None] = mapped_column(String(300), nullable=True)


class CodeSymbol(Base):
    __tablename__ = "code_symbols"
    __table_args__ = (
        Index("ix_code_symbols_project_name", "code_project_id", "name"),
        Index("ix_code_symbols_file_id", "file_id"),
        CheckConstraint("kind IN ('class','function','method')", name="ck_code_symbols_kind"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code_project_id: Mapped[int] = mapped_column(ForeignKey("code_projects.id", ondelete="CASCADE"), nullable=False)
    file_id: Mapped[int] = mapped_column(ForeignKey("code_files.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    qualname: Mapped[str] = mapped_column(String(400), nullable=False)
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    signature: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    doc: Mapped[str] = mapped_column(String(220), nullable=False, default="")


class CodeEdge(Base):
    """A dependency fact: ``import`` (file -> module, resolved to a repo file
    when possible) or ``ref`` (a call to a name that the repository defines;
    name-based, so approximate)."""

    __tablename__ = "code_edges"
    __table_args__ = (
        CheckConstraint("kind IN ('import','ref')", name="ck_code_edges_kind"),
        Index("ix_code_edges_project_kind_name", "code_project_id", "kind", "name"),
        Index("ix_code_edges_file_id", "file_id"),
        Index("ix_code_edges_target_file_id", "target_file_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code_project_id: Mapped[int] = mapped_column(ForeignKey("code_projects.id", ondelete="CASCADE"), nullable=False)
    file_id: Mapped[int] = mapped_column(ForeignKey("code_files.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    target_file_id: Mapped[int | None] = mapped_column(ForeignKey("code_files.id", ondelete="SET NULL"), nullable=True)
    line: Mapped[int] = mapped_column(Integer, nullable=False)
    container: Mapped[str] = mapped_column(String(400), nullable=False, default="")


class CodeChunk(Base):
    __tablename__ = "code_chunks"
    __table_args__ = (
        Index("ix_code_chunks_file_id", "file_id"),
        Index("ix_code_chunks_project_id", "code_project_id"),
        Index("ix_code_chunks_search_tsv", "search_tsv", postgresql_using="gin"),
        Index(
            "ix_code_chunks_embedding_hnsw", "embedding", postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    code_project_id: Mapped[int] = mapped_column(ForeignKey("code_projects.id", ondelete="CASCADE"), nullable=False)
    file_id: Mapped[int] = mapped_column(ForeignKey("code_files.id", ondelete="CASCADE"), nullable=False)
    path: Mapped[str] = mapped_column(String(400), nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS), nullable=True)
    search_tsv: Mapped[str] = mapped_column(TSVECTOR, Computed(CHUNK_FTS, persisted=True))


class CodeTask(Base):
    """One coding job on one branch in its own worktree. Execution is an
    ordinary autonomous goal run (``run_id``); this row adds the branch,
    the commits, the user's approval and the pull request."""

    __tablename__ = "code_tasks"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft','running','ready','failed','published','discarded')", name="ck_code_tasks_status"
        ),
        CheckConstraint(
            "review_verdict IS NULL OR review_verdict IN ('clean','attention','blocked')",
            name="ck_code_tasks_review_verdict",
        ),
        UniqueConstraint("code_project_id", "branch", name="uq_code_tasks_project_branch"),
        Index("ix_code_tasks_owner_id_id", "owner_id", "id"),
        Index("ix_code_tasks_run_id", "run_id"),
        Index("ix_code_tasks_project_status", "code_project_id", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    code_project_id: Mapped[int] = mapped_column(ForeignKey("code_projects.id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("workflow_runs.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    branch: Mapped[str] = mapped_column(String(120), nullable=False)
    base_commit: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    review_verdict: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # The commit the user approved for publishing, and what they acknowledged.
    approved_commit: Mapped[str | None] = mapped_column(String(40), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_acknowledged: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    pull_request: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CodeReview(Base):
    __tablename__ = "code_reviews"
    __table_args__ = (
        CheckConstraint("verdict IN ('clean','attention','blocked')", name="ck_code_reviews_verdict"),
        Index("ix_code_reviews_task_id_id", "task_id", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("code_tasks.id", ondelete="CASCADE"), nullable=False)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    # What was reviewed: the working tree's diff against the task base.
    diff_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    head_commit: Mapped[str] = mapped_column(String(40), nullable=False)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)
    findings: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tests: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    reviewer_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reviewer_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = _ts()


class CodeCommand(Base):
    """One approved-profile execution in the sandbox, for the terminal view."""

    __tablename__ = "code_commands"
    __table_args__ = (
        CheckConstraint("requested_by IN ('user','agent')", name="ck_code_commands_requested_by"),
        Index("ix_code_commands_task_id_id", "task_id", "id"),
        Index("ix_code_commands_sandbox_id", "sandbox_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    task_id: Mapped[int] = mapped_column(ForeignKey("code_tasks.id", ondelete="CASCADE"), nullable=False)
    sandbox_id: Mapped[int | None] = mapped_column(ForeignKey("sandboxes.id", ondelete="SET NULL"), nullable=True)
    profile: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(String(300), nullable=False)
    requested_by: Mapped[str] = mapped_column(String(8), nullable=False)
    created_at: Mapped[datetime] = _ts()

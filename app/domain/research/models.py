from datetime import datetime

from sqlalchemy import (
    Boolean,
    Computed,
    CheckConstraint,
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

CLAIM_KINDS = ("fact", "estimate")
CLAIM_STATUSES = ("verified", "single_source", "contradicted", "outdated", "unsupported")

# Generated tsvector columns (like memories.content_tsv) back the
# full-text search of the evidence library.
SOURCE_FTS = "to_tsvector('simple', coalesce(title,'') || ' ' || coalesce(snippet,'') || ' ' || coalesce(content,''))"
CLAIM_FTS = "to_tsvector('simple', claim_text)"


class ResearchSession(Base):
    """One research question and its saved outcome.

    Execution is an ordinary autonomous goal run (``run_id``): planning,
    plan approval/editing, delegation, critic review, budgets, pause /
    resume / retry all belong to that run. This row adds what the run
    does not model: the subquestions, the lineage of updates
    (``parent_id``) and the structured, cited report.
    """

    __tablename__ = "research_sessions"
    __table_args__ = (
        CheckConstraint(
            "report_status IN ('pending','ready','failed')", name="ck_research_report_status"
        ),
        Index("ix_research_sessions_owner_id_id", "owner_id", "id"),
        Index("ix_research_sessions_run_id", "run_id"),
        Index("ix_research_sessions_parent_id", "parent_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("research_sessions.id", ondelete="SET NULL"), nullable=True
    )
    run_id: Mapped[int | None] = mapped_column(ForeignKey("workflow_runs.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    depth: Mapped[str] = mapped_column(String(16), nullable=False, default="standard")
    subquestions: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    report_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    report: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    report_markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    report_generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ResearchSource(Base):
    """A source in a research's library. ``url_hash`` is the SHA-256 of the
    canonical URL: one row per distinct source per research, with every
    discovery recorded in ``provenance``."""

    __tablename__ = "research_sources"
    __table_args__ = (
        UniqueConstraint("research_id", "url_hash", name="uq_research_sources_research_url"),
        Index("ix_research_sources_owner_id_id", "owner_id", "id"),
        Index("ix_research_sources_domain", "owner_id", "domain"),
        Index("ix_research_sources_search_tsv", "search_tsv", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    research_id: Mapped[int] = mapped_column(
        ForeignKey("research_sessions.id", ondelete="CASCADE"), nullable=False
    )
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    url: Mapped[str] = mapped_column(String(2000), nullable=False)
    canonical_url: Mapped[str] = mapped_column(String(2000), nullable=False)
    url_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    snippet: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Text of the page as returned by web_read (bounded); NULL = only seen
    # in search results.
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fetched: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    carried_from_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provenance: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    search_tsv: Mapped[str] = mapped_column(TSVECTOR, Computed(SOURCE_FTS, persisted=True))


class ResearchClaim(Base):
    """A verified-or-not statement of the report (searchable evidence)."""

    __tablename__ = "research_claims"
    __table_args__ = (
        CheckConstraint("kind IN ('fact','estimate')", name="ck_research_claims_kind"),
        CheckConstraint(
            "status IN ('verified','single_source','contradicted','outdated','unsupported')",
            name="ck_research_claims_status",
        ),
        Index("ix_research_claims_research_id", "research_id"),
        Index("ix_research_claims_owner_id_id", "owner_id", "id"),
        Index("ix_research_claims_search_tsv", "search_tsv", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    research_id: Mapped[int] = mapped_column(
        ForeignKey("research_sessions.id", ondelete="CASCADE"), nullable=False
    )
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    claim_text: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    time_sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    section: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    # [{"source_id": int, "quote": str}] -- quotes verified against stored text.
    supporting: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    contradicting: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    independent_domains: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    challenge: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    search_tsv: Mapped[str] = mapped_column(TSVECTOR, Computed(CLAIM_FTS, persisted=True))

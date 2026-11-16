"""Knowledge graph: entities and typed relationships, in PostgreSQL.

Every row belongs to one user; ``project_id`` NULL means user-wide.
Entities and relations carry evidence rows (``kg_evidence``) naming the
conversation, research session, repository, file or memory they were
learned from. Memories link to the entities they mention
(``memory_entity_links``), which is what makes relationship-based
retrieval possible without a second memory store.
"""
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.domain.memory.models import MEMORY_CERTAINTIES, MEMORY_SOURCE_TYPES, _in

ENTITY_TYPES = (
    "person", "organization", "project", "concept", "document", "decision",
    "repository", "technology", "event", "other",
)
ENTITY_STATUSES = ("active", "archived")


class KgEntity(Base):
    __tablename__ = "kg_entities"
    __table_args__ = (
        CheckConstraint(_in("type", ENTITY_TYPES), name="ck_kg_entities_type"),
        CheckConstraint(_in("status", ENTITY_STATUSES), name="ck_kg_entities_status"),
        CheckConstraint(_in("certainty", MEMORY_CERTAINTIES), name="ck_kg_entities_certainty"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_kg_entities_confidence"),
        # One entity per (user, project scope, type, normalised name).
        Index(
            "uq_kg_entities_identity",
            "user_id",
            text("COALESCE(project_id, 0)"),
            "type",
            "normalized_name",
            unique=True,
        ),
        Index("ix_kg_entities_user_id_id", "user_id", "id"),
        Index("ix_kg_entities_project_id", "project_id"),
        Index("ix_kg_entities_search_tsv", "search_tsv", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    type: Mapped[str] = mapped_column(String(24), nullable=False, default="concept")
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    certainty: Mapped[str] = mapped_column(String(16), nullable=False, default="inferred")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.7)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    search_tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('simple', name || ' ' || description)", persisted=True),
    )


class KgRelation(Base):
    __tablename__ = "kg_relations"
    __table_args__ = (
        CheckConstraint("source_entity_id <> target_entity_id", name="ck_kg_relations_no_self"),
        CheckConstraint(_in("status", ENTITY_STATUSES), name="ck_kg_relations_status"),
        CheckConstraint(_in("certainty", MEMORY_CERTAINTIES), name="ck_kg_relations_certainty"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_kg_relations_confidence"),
        Index(
            "uq_kg_relations_edge",
            "user_id",
            "source_entity_id",
            "target_entity_id",
            "relation_type",
            unique=True,
        ),
        Index("ix_kg_relations_source", "source_entity_id"),
        Index("ix_kg_relations_target", "target_entity_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    source_entity_id: Mapped[int] = mapped_column(
        ForeignKey("kg_entities.id", ondelete="CASCADE"), nullable=False
    )
    target_entity_id: Mapped[int] = mapped_column(
        ForeignKey("kg_entities.id", ondelete="CASCADE"), nullable=False
    )
    relation_type: Mapped[str] = mapped_column(String(48), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    certainty: Mapped[str] = mapped_column(String(16), nullable=False, default="inferred")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.7)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class KgEvidence(Base):
    """Provenance of one entity or one relation."""

    __tablename__ = "kg_evidence"
    __table_args__ = (
        CheckConstraint(_in("source_type", MEMORY_SOURCE_TYPES), name="ck_kg_evidence_type"),
        CheckConstraint(
            "(entity_id IS NOT NULL) <> (relation_id IS NOT NULL)", name="ck_kg_evidence_subject"
        ),
        Index("ix_kg_evidence_entity_id", "entity_id"),
        Index("ix_kg_evidence_relation_id", "relation_id"),
        Index("ix_kg_evidence_user_source", "user_id", "source_type", "source_id"),
        Index("ix_kg_evidence_memory_id", "memory_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    entity_id: Mapped[int | None] = mapped_column(
        ForeignKey("kg_entities.id", ondelete="CASCADE"), nullable=True
    )
    relation_id: Mapped[int | None] = mapped_column(
        ForeignKey("kg_relations.id", ondelete="CASCADE"), nullable=True
    )
    memory_id: Mapped[int | None] = mapped_column(
        ForeignKey("memories.id", ondelete="SET NULL"), nullable=True
    )
    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    source_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_ref: Mapped[str | None] = mapped_column(String(500), nullable=True)
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class MemoryEntityLink(Base):
    """A memory mentions an entity."""

    __tablename__ = "memory_entity_links"
    __table_args__ = (
        PrimaryKeyConstraint("memory_id", "entity_id", name="pk_memory_entity_links"),
        Index("ix_memory_entity_links_entity_id", "entity_id"),
    )

    memory_id: Mapped[int] = mapped_column(
        ForeignKey("memories.id", ondelete="CASCADE"), nullable=False
    )
    entity_id: Mapped[int] = mapped_column(
        ForeignKey("kg_entities.id", ondelete="CASCADE"), nullable=False
    )

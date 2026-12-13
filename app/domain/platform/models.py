"""Platform-wide configuration and the public contact inbox.

``platform_settings`` is the durable source of truth for runtime
configuration a super administrator can change without a redeploy
(feature flags, registration policy, maintenance mode, announcement).
Workers read it through ``PlatformSettingsService``, which keeps a short
in-process cache; nothing about it lives only in Redis.
"""
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

CONTACT_KINDS = ("contact", "support", "feedback", "sales", "security")
CONTACT_STATUSES = ("new", "handled", "spam")


class PlatformSetting(Base):
    __tablename__ = "platform_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ContactMessage(Base):
    __tablename__ = "contact_messages"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('contact','support','feedback','sales','security')",
            name="ck_contact_messages_kind",
        ),
        CheckConstraint("status IN ('new','handled','spam')", name="ck_contact_messages_status"),
        Index("ix_contact_messages_status_id", "status", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="new", server_default="new")
    handled_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


SUPPORT_GRANT_STATUSES = ("pending", "approved", "denied", "revoked")


class SupportAccessGrant(Base):
    """Consent-based, time-limited support access to one user's private
    content. A super administrator requests it with a reason; it confers
    nothing until the user approves, and nothing after ``expires_at`` or
    a revocation. "Expired" is derived from ``expires_at`` at read time,
    never stored, so there is no window where a stale status grants
    access. Scope is read-only conversations; credentials, API keys and
    password hashes are never reachable through it."""

    __tablename__ = "support_access_grants"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','approved','denied','revoked')", name="ck_support_access_grants_status"
        ),
        CheckConstraint(
            "duration_minutes BETWEEN 15 AND 1440", name="ck_support_access_grants_duration"
        ),
        Index("ix_support_access_grants_user_id_id", "user_id", "id"),
        Index("ix_support_access_grants_requested_by_id", "requested_by", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    requested_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str] = mapped_column(String(300), nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", server_default="pending")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


CONTENT_KINDS = ("docs", "changelog")


class ContentEntry(Base):
    """A documentation page or changelog entry managed in the control
    center. The live row holds the current draft; ``published_version``
    points at the revision the public site serves (NULL = unpublished).
    Every save appends an immutable ``ContentRevision``."""

    __tablename__ = "content_entries"
    __table_args__ = (
        CheckConstraint("kind IN ('docs','changelog')", name="ck_content_entries_kind"),
        CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name="ck_content_entries_slug"),
        UniqueConstraint("kind", "slug", name="uq_content_entries_kind_slug"),
        Index(
            "ix_content_entries_published",
            "kind", "published_at",
            postgresql_where=text("published_version IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str] = mapped_column(String(400), nullable=False, default="", server_default="")
    body: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    published_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ContentRevision(Base):
    __tablename__ = "content_revisions"
    __table_args__ = (UniqueConstraint("entry_id", "version", name="uq_content_revisions_entry_version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("content_entries.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

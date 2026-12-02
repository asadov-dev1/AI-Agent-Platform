"""Marketplace ecosystem: publishers, listings, immutable versions,
installs, reviews, moderation history, integration credentials and usage
attribution.

Durable truth lives here (PostgreSQL); nothing about publication or
installation state is kept only in Redis.
"""
import enum
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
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
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

KINDS = ("agent", "tool", "workflow_template", "integration")
LISTING_STATUSES = ("draft", "published", "suspended", "removed")
VERSION_STATUSES = ("draft", "in_review", "approved", "rejected", "yanked")
INSTALL_STATUSES = ("enabled", "disabled", "suspended")
PRICING_MODELS = ("free", "paid", "subscription")  # paid = one-time purchase
BILLING_INTERVALS = ("month", "year")
MAX_TRIAL_DAYS = 90
VISIBILITIES = ("public", "unlisted", "private")


class ListingStatus(str, enum.Enum):
    draft = "draft"
    published = "published"
    suspended = "suspended"
    removed = "removed"


class VersionStatus(str, enum.Enum):
    draft = "draft"
    in_review = "in_review"
    approved = "approved"
    rejected = "rejected"
    yanked = "yanked"


class InstallStatus(str, enum.Enum):
    enabled = "enabled"
    disabled = "disabled"
    suspended = "suspended"  # by moderation; the user cannot re-enable


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


def _now() -> "mapped_column":
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Publisher(Base):
    """A developer's publishing identity; one per user."""

    __tablename__ = "marketplace_publishers"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    slug: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(80), nullable=False)
    website: Mapped[str | None] = mapped_column(String(255), nullable=True)
    bio: Mapped[str | None] = mapped_column(String(500), nullable=True)
    verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    suspended: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = _now()


class Listing(Base):
    __tablename__ = "marketplace_listings"
    __table_args__ = (
        CheckConstraint(_in("kind", KINDS), name="ck_mp_listings_kind"),
        CheckConstraint(_in("status", LISTING_STATUSES), name="ck_mp_listings_status"),
        CheckConstraint(_in("pricing_model", PRICING_MODELS), name="ck_mp_listings_pricing"),
        CheckConstraint(_in("visibility", VISIBILITIES), name="ck_mp_listings_visibility"),
        CheckConstraint(
            "(pricing_model = 'free' AND price_cents = 0 AND billing_interval IS NULL AND trial_days = 0) OR "
            "(pricing_model = 'paid' AND price_cents > 0 AND billing_interval IS NULL AND trial_days = 0) OR "
            "(pricing_model = 'subscription' AND price_cents > 0 AND billing_interval IN ('month','year') "
            "AND trial_days BETWEEN 0 AND 90)",
            name="ck_mp_listings_price_consistent",
        ),
        CheckConstraint("rating_count >= 0 AND install_count >= 0", name="ck_mp_listings_counters"),
        Index("ix_mp_listings_publisher_id_id", "publisher_id", "id"),
        Index(
            "ix_mp_listings_discovery",
            "kind",
            "category",
            "install_count",
            postgresql_where=text("status = 'published'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    publisher_id: Mapped[int] = mapped_column(
        ForeignKey("marketplace_publishers.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    summary: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    tags: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    pricing_model: Mapped[str] = mapped_column(String(16), nullable=False, default="free")
    price_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="USD", server_default="USD")
    # Only for pricing_model='subscription': month | year, and free-trial days.
    billing_interval: Mapped[str | None] = mapped_column(String(8), nullable=True)
    trial_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    # public: discoverable; unlisted: reachable by direct slug link only;
    # private: only the publisher can see and install it.
    visibility: Mapped[str] = mapped_column(
        String(10), nullable=False, default="public", server_default="public"
    )
    published_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("marketplace_versions.id", ondelete="SET NULL", use_alter=True,
                   name="fk_mp_listings_published_version"),
        nullable=True,
    )
    install_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    rating_sum: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    rating_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Version(Base):
    """One release. Once submitted for review, ``manifest`` and ``content``
    never change (``content_hash`` pins them)."""

    __tablename__ = "marketplace_versions"
    __table_args__ = (
        CheckConstraint(_in("status", VERSION_STATUSES), name="ck_mp_versions_status"),
        UniqueConstraint("listing_id", "version", name="uq_mp_versions_listing_version"),
        Index("ix_mp_versions_status_id", "status", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("marketplace_listings.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    changelog: Mapped[str] = mapped_column(String(2000), nullable=False, default="")
    capabilities: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    risk_level: Mapped[str] = mapped_column(String(8), nullable=False, default="low")
    min_platform_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    content: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    review_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _now()


class Install(Base):
    __tablename__ = "marketplace_installs"
    __table_args__ = (
        CheckConstraint(_in("status", INSTALL_STATUSES), name="ck_mp_installs_status"),
        UniqueConstraint("user_id", "listing_id", name="uq_mp_installs_user_listing"),
        Index("ix_mp_installs_listing_id", "listing_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("marketplace_listings.id", ondelete="CASCADE"), nullable=False
    )
    version_id: Mapped[int] = mapped_column(
        ForeignKey("marketplace_versions.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="enabled")
    granted_capabilities: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    config: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # What this install materialised for the user (nullable: absent while
    # disabled or for kinds that need none).
    custom_agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("custom_agents.id", ondelete="SET NULL"), nullable=True
    )
    workflow_id: Mapped[int | None] = mapped_column(
        ForeignKey("workflows.id", ondelete="SET NULL"), nullable=True
    )
    health_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    health_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    health_detail: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Review(Base):
    __tablename__ = "marketplace_reviews"
    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 5", name="ck_mp_reviews_rating"),
        UniqueConstraint("listing_id", "user_id", name="uq_mp_reviews_listing_user"),
        Index("ix_mp_reviews_listing_id_id", "listing_id", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("marketplace_listings.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    body: Mapped[str] = mapped_column(String(2000), nullable=False, default="")
    hidden: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    report_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ReviewReport(Base):
    """One user's abuse report against a review (one per reporter)."""

    __tablename__ = "marketplace_review_reports"
    __table_args__ = (
        UniqueConstraint("review_id", "reporter_id", name="uq_mp_review_reports_review_reporter"),
        Index("ix_mp_review_reports_reporter_id", "reporter_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    review_id: Mapped[int] = mapped_column(
        ForeignKey("marketplace_reviews.id", ondelete="CASCADE"), nullable=False
    )
    reporter_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(300), nullable=False, default="", server_default="")
    created_at: Mapped[datetime] = _now()


class ModerationEvent(Base):
    """Append-only moderation / lifecycle history for a listing."""

    __tablename__ = "marketplace_moderation_events"
    __table_args__ = (Index("ix_mp_moderation_listing_id_id", "listing_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("marketplace_listings.id", ondelete="CASCADE"), nullable=False
    )
    version_id: Mapped[int | None] = mapped_column(
        ForeignKey("marketplace_versions.id", ondelete="SET NULL"), nullable=True
    )
    actor_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = _now()


class IntegrationCredential(Base):
    """Encrypted credentials of one integration install. The ciphertext is
    never returned by any API; only ``hint`` is."""

    __tablename__ = "marketplace_integration_credentials"

    install_id: Mapped[int] = mapped_column(
        ForeignKey("marketplace_installs.id", ondelete="CASCADE"), primary_key=True
    )
    auth_type: Mapped[str] = mapped_column(String(16), nullable=False)
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    hint: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class UsageEvent(Base):
    """Usage attribution: which listing/version was used by whom, credited
    to which publisher. No money is computed or moved here."""

    __tablename__ = "marketplace_usage_events"
    __table_args__ = (
        Index("ix_mp_usage_publisher_created", "publisher_id", "created_at"),
        Index("ix_mp_usage_listing_created", "listing_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    listing_id: Mapped[int] = mapped_column(
        ForeignKey("marketplace_listings.id", ondelete="CASCADE"), nullable=False
    )
    version_id: Mapped[int | None] = mapped_column(
        ForeignKey("marketplace_versions.id", ondelete="SET NULL"), nullable=True
    )
    publisher_id: Mapped[int] = mapped_column(
        ForeignKey("marketplace_publishers.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    event: Mapped[str] = mapped_column(String(24), nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_at: Mapped[datetime] = _now()

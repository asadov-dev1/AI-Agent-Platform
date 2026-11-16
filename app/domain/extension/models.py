from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

EXTENSION_BROWSERS = ("chrome", "firefox")
PAIRING_STATUSES = ("pending", "approved", "denied", "redeemed")


class ExtensionPairing(Base):
    """One device-authorization attempt by a browser extension (RFC 8628
    shaped). The extension holds the secret ``device_code``; the user sees
    only the short ``user_code`` and approves it inside the signed-in
    platform UI. Only SHA-256 digests of both codes are stored. Redemption
    is a single compare-and-set from ``approved`` to ``redeemed`` that mints
    the scoped API key, so the key plaintext exists nowhere before then."""

    __tablename__ = "extension_pairings"
    __table_args__ = (
        CheckConstraint("status IN ('pending','approved','denied','redeemed')", name="ck_extension_pairings_status"),
        CheckConstraint("browser IN ('chrome','firefox')", name="ck_extension_pairings_browser"),
        Index("ix_extension_pairings_expires_at", "expires_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    device_code_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    user_code_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    browser: Mapped[str] = mapped_column(String(10), nullable=False)
    device_name: Mapped[str] = mapped_column(String(80), nullable=False)
    extension_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="pending", server_default="pending")
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    # What the user granted at approval time: {"actions": [...], "page_content": bool}.
    granted: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    request_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ExtensionConnection(Base):
    """An installed browser extension connected to a user's account.

    Credential = one ``api_keys`` row (scoped, rate limited, revocable by
    the existing key machinery). This row adds what keys cannot express:
    which extension actions the user allows, whether full page content may
    be sent, and per-domain rules enforced server-side."""

    __tablename__ = "extension_connections"
    __table_args__ = (
        CheckConstraint("browser IN ('chrome','firefox')", name="ck_extension_connections_browser"),
        Index("ix_extension_connections_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    api_key_id: Mapped[int | None] = mapped_column(
        ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True, unique=True
    )
    browser: Mapped[str] = mapped_column(String(10), nullable=False)
    device_name: Mapped[str] = mapped_column(String(80), nullable=False)
    extension_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    permissions: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # {"example.com": "allow" | "block"}; a rule covers subdomains.
    domain_rules: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    action_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

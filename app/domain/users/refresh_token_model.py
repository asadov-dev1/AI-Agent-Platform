from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class RefreshToken(Base):
    """Master Spec Sec. 12: refresh token rotation, token revocation.

    Only a hash of the raw token is ever stored (Argon2id would be
    overkill/slow for a high-entropy random token that isn't a human
    password -- SHA-256 is the correct tool here, same reasoning as
    why we don't Argon2id API keys). token_family_id groups every
    token descended from one original login: rotating issues a new
    row in the same family and marks the old one rotated_at; a stolen,
    already-rotated token being replayed is detected by "found but
    rotated_at is not null" and revokes the whole family, not just
    the one token.
    """

    __tablename__ = "refresh_tokens"
    __table_args__ = (
        Index("ix_refresh_tokens_family", "token_family_id"),
        Index("ix_refresh_tokens_device_id", "device_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    token_family_id: Mapped[str] = mapped_column(String(36), nullable=False)
    # The registered device this session belongs to (NULL = no device, e.g.
    # a plain API login). Revoking the device revokes every token bound to it.
    device_id: Mapped[int | None] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

"""Per-user provider/model preferences (Provider Management).

One row per user. Both values are re-validated against the operator's
server-side allow-list every time they are used, so a model the operator
withdraws later is ignored instead of being sent to a provider.
"""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class UserModelPreference(Base):
    __tablename__ = "user_model_preferences"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # Used when a request names no model and no project/agent default applies.
    default_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # None = the platform's configured fallback chain; [] = no fallback;
    # a list = this ordered chain (every entry from the allow-list).
    fallback_models: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

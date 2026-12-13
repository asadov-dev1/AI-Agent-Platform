"""Per-user provider/model preferences (Provider Management).

One row per user. Both values are re-validated against the operator's
server-side allow-list every time they are used, so a model the operator
withdraws later is ignored instead of being sent to a provider.
"""
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, Text, func, true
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


class LlmProvider(Base):
    """An OpenAI-compatible AI provider added from the Super Admin panel,
    with no environment or code change. Its models are addressed as
    ``p/<slug>/<model>``. The API key is stored only Fernet-encrypted
    (secret_box, purpose ``llm-provider-key``) and is never returned by the
    API: only a 4-character hint."""

    __tablename__ = "llm_providers"
    __table_args__ = (
        CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name="ck_llm_providers_slug"),
        CheckConstraint("endpoint LIKE 'https://%'", name="ck_llm_providers_https"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(80), nullable=False)
    # Full chat-completions URL, like OPENROUTER_BASE_URL.
    endpoint: Mapped[str] = mapped_column(String(300), nullable=False)
    api_key_sealed: Mapped[str] = mapped_column(Text, nullable=False)
    api_key_hint: Mapped[str] = mapped_column(String(8), nullable=False)
    models: Mapped[list] = mapped_column(JSONB, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

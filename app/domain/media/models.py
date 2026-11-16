"""Multimodal derived data.

The uploaded bytes stay in file storage and the searchable text lives on
``ProjectFile.extracted_text`` (so chat, agents, tools and memory read
media exactly like any other file). ``MediaAsset`` keeps the structured
side: duration, timestamped segments and frame descriptions.
PostgreSQL is the only source of truth.
"""
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class MediaAsset(Base):
    __tablename__ = "media_assets"
    __table_args__ = (
        CheckConstraint("kind IN ('image','audio','video')", name="ck_media_assets_kind"),
        CheckConstraint(
            "status IN ('pending','processing','ready','failed','skipped')",
            name="ck_media_assets_status",
        ),
        Index("ix_media_assets_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(
        ForeignKey("project_files.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pending")
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    transcript: Mapped[str | None] = mapped_column(Text, nullable=True)
    segments: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default="[]")
    frames: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default="[]")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MediaPreference(Base):
    """Per-user privacy controls for media."""

    __tablename__ = "media_preferences"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # False: no audio/image/video bytes or text are sent to an external
    # provider (uploads are stored but not analysed; voice endpoints refuse).
    allow_external_processing: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    # True: the original media file is deleted once analysis succeeds; only
    # the derived transcript / description is kept.
    delete_source_after_processing: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    tts_voice: Mapped[str | None] = mapped_column(String(40), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

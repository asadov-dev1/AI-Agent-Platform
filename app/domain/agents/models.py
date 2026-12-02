import enum
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class AgentVisibility(str, enum.Enum):
    private = "private"
    public = "public"


class AgentReviewStatus(str, enum.Enum):
    none = "none"
    pending = "pending"
    approved = "approved"
    rejected = "rejected"


class CustomAgent(Base):
    """A user-defined agent: a system prompt plus an explicit tool
    allow-list.

    A private agent is usable only by its owner. To appear in the
    marketplace it must be ``public`` AND ``approved`` by a moderator;
    editing the prompt or tools of a published agent sends it back to
    ``pending`` so other users never run an unreviewed prompt.
    """

    __tablename__ = "custom_agents"
    __table_args__ = (
        CheckConstraint(
            "visibility IN ('private','public')", name="ck_custom_agents_visibility"
        ),
        CheckConstraint(
            "review_status IN ('none','pending','approved','rejected')",
            name="ck_custom_agents_review_status",
        ),
        Index("ix_custom_agents_owner_id_id", "owner_id", "id"),
        Index(
            "ix_custom_agents_marketplace",
            "install_count",
            "id",
            postgresql_where=text("visibility = 'public' AND review_status = 'approved'"),
        ),
        Index(
            "ix_custom_agents_pending_review",
            "id",
            postgresql_where=text("review_status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    allowed_tool_ids: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    default_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    visibility: Mapped[str] = mapped_column(
        String(16), nullable=False, default=AgentVisibility.private.value
    )
    review_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=AgentReviewStatus.none.value
    )
    review_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Materialised from a marketplace install: the publisher's prompt is
    # never shown to the installer and the agent is changed only through
    # the install (update / configure / uninstall).
    marketplace_managed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    install_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AgentInstall(Base):
    """A user's installation of a marketplace agent."""

    __tablename__ = "agent_installs"
    __table_args__ = (Index("ix_agent_installs_agent_id", "agent_id"),)

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    agent_id: Mapped[int] = mapped_column(
        ForeignKey("custom_agents.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

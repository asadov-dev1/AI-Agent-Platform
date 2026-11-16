from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, LargeBinary, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.database.base import Base


class BrowserSession(Base):
    """A persistent browser identity (cookies/localStorage + last URL).

    Owned by one user, bound to one project and -- when an agent opened it --
    to one task scope (``scope_key``, e.g. ``exec:12`` or ``wfrun:7``), so
    another task of the same user cannot drive or read it. The storage state
    is Fernet-encrypted at rest and is never returned by any API or tool.
    """

    __tablename__ = "browser_sessions"
    __table_args__ = (
        CheckConstraint("status IN ('active','closed')", name="ck_browser_sessions_status"),
        Index("ix_browser_sessions_owner_status", "owner_id", "status"),
        Index("ix_browser_sessions_owner_scope", "owner_id", "scope_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    scope_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="active")
    current_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    allowed_domains: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    storage_state_enc: Mapped[str | None] = deferred(mapped_column(Text, nullable=True))
    # Interactive elements of the last observed page (refs the next run may use).
    last_elements: Mapped[list] = deferred(
        mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    )
    action_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BrowserAction(Base):
    """One batch of browser steps: its request, outcome and screenshot."""

    __tablename__ = "browser_actions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued','running','completed','failed','blocked','cancelled','timed_out')",
            name="ck_browser_actions_status",
        ),
        CheckConstraint("requested_by IN ('user','agent','workflow')", name="ck_browser_actions_requested_by"),
        Index("ix_browser_actions_session_id", "session_id", "id"),
        Index("ix_browser_actions_owner_id", "owner_id", "id"),
        Index("ix_browser_actions_sandbox_id", "sandbox_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("browser_sessions.id", ondelete="CASCADE"), nullable=False)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    sandbox_id: Mapped[int | None] = mapped_column(ForeignKey("sandboxes.id", ondelete="SET NULL"), nullable=True)
    approval_id: Mapped[int | None] = mapped_column(ForeignKey("tool_approvals.id", ondelete="SET NULL"), nullable=True)
    requested_by: Mapped[str] = mapped_column(String(12), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="queued")
    # Steps as requested, with typed text redacted for credential fields.
    steps: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    sensitive_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    results: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    violations: Mapped[list] = mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    page_text: Mapped[str | None] = deferred(mapped_column(Text, nullable=True))
    elements: Mapped[list] = deferred(
        mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    )
    screenshot: Mapped[bytes | None] = deferred(mapped_column(LargeBinary, nullable=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

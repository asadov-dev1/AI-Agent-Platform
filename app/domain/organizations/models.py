from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer,
    Numeric, String, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

ORG_STATUSES = ("active", "suspended", "deleted")
INVITATION_STATUSES = ("pending", "accepted", "declined", "revoked", "expired")
POLICY_KINDS = ("agent", "integration")
POLICY_MODES = ("open", "allowlist")
SHARE_TYPES = ("agent", "workflow", "goal", "knowledge")


def _ts(**kw):
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False, **kw)


class Organization(Base):
    __tablename__ = "organizations"
    __table_args__ = (
        CheckConstraint("status IN ('active','suspended','deleted')", name="ck_organizations_status"),
        CheckConstraint("agent_policy_mode IN ('open','allowlist')", name="ck_organizations_agent_policy"),
        CheckConstraint("integration_policy_mode IN ('open','allowlist')", name="ck_organizations_integration_policy"),
        CheckConstraint("session_max_age_hours IS NULL OR session_max_age_hours > 0", name="ck_organizations_session_age"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    # RESTRICT: ownership must be transferred before an owner account can go.
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    require_mfa: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    session_max_age_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    agent_policy_mode: Mapped[str] = mapped_column(String(12), nullable=False, server_default="open")
    integration_policy_mode: Mapped[str] = mapped_column(String(12), nullable=False, server_default="open")
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    # Deletion lifecycle: deleted_at starts the retention window, purged_at marks
    # a finished purge (the row itself stays: audit_logs keep referencing it).
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OrganizationMember(Base):
    __tablename__ = "organization_members"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", name="uq_organization_members_org_user"),
        Index("ix_organization_members_user_id", "user_id"),
        CheckConstraint(
            "role IN ('owner','admin','developer','member','viewer')", name="ck_organization_members_role"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = _ts()


class OrganizationInvitation(Base):
    """An invitation addressed to an existing account by username. The
    invitee accepts while authenticated as that account, so no bearer
    token is minted or mailed."""

    __tablename__ = "organization_invitations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','accepted','declined','revoked','expired')", name="ck_org_invitations_status"
        ),
        CheckConstraint(
            "role IN ('admin','developer','member','viewer')", name="ck_org_invitations_role"
        ),
        Index("ix_org_invitations_invitee", "invitee_user_id", "status"),
        Index(
            "uq_org_invitations_pending", "organization_id", "invitee_user_id",
            unique=True, postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    invitee_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    invited_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = _ts()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OrganizationPolicyEntry(Base):
    """One allowed subject of an allowlist policy (agent id such as
    ``general`` / ``custom:12``, or an integration provider key). Only
    consulted when the matching ``*_policy_mode`` is ``allowlist``."""

    __tablename__ = "organization_policy_entries"
    __table_args__ = (
        UniqueConstraint("organization_id", "kind", "subject", name="uq_org_policy_entries"),
        CheckConstraint("kind IN ('agent','integration')", name="ck_org_policy_entries_kind"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    subject: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = _ts()


class OrganizationQuota(Base):
    """Team limits over org-scoped usage. NULL / 0 = unlimited."""

    __tablename__ = "organization_quotas"
    __table_args__ = (
        CheckConstraint("monthly_token_limit IS NULL OR monthly_token_limit >= 0", name="ck_org_quota_tokens"),
        CheckConstraint("monthly_cost_limit_usd IS NULL OR monthly_cost_limit_usd >= 0", name="ck_org_quota_cost"),
        CheckConstraint("daily_message_limit IS NULL OR daily_message_limit >= 0", name="ck_org_quota_messages"),
        CheckConstraint(
            "member_daily_message_limit IS NULL OR member_daily_message_limit >= 0", name="ck_org_quota_member_messages"
        ),
    )

    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    monthly_token_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    monthly_cost_limit_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    daily_message_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    member_daily_message_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class OrganizationShare(Base):
    """A member's agent / workflow / goal / knowledge entity made
    available to the whole organization. The only path by which a
    non-owner reaches another member's resource."""

    __tablename__ = "organization_shares"
    __table_args__ = (
        UniqueConstraint("organization_id", "resource_type", "resource_id", name="uq_org_shares_resource"),
        CheckConstraint(
            "resource_type IN ('agent','workflow','goal','knowledge')", name="ck_org_shares_type"
        ),
        Index("ix_org_shares_owner", "shared_by"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(16), nullable=False)
    resource_id: Mapped[int] = mapped_column(Integer, nullable=False)
    shared_by: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = _ts()


class OrganizationSsoConfig(Base):
    """OpenID Connect single sign-on for one organization."""

    __tablename__ = "organization_sso_configs"
    __table_args__ = (
        CheckConstraint("default_role IN ('admin','developer','member','viewer')", name="ck_org_sso_role"),
    )

    organization_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )
    issuer: Mapped[str] = mapped_column(String(255), nullable=False)
    client_id: Mapped[str] = mapped_column(String(255), nullable=False)
    client_secret_encrypted: Mapped[str] = mapped_column(String(2048), nullable=False)
    allowed_email_domains: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    default_role: Mapped[str] = mapped_column(String(16), nullable=False, server_default="member")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class SsoIdentity(Base):
    __tablename__ = "sso_identities"
    __table_args__ = (
        UniqueConstraint("organization_id", "subject", name="uq_sso_identities_org_subject"),
        Index("ix_sso_identities_user_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = _ts()


class UserMfa(Base):
    """TOTP second factor. ``enabled_at`` NULL = enrolment started but
    never confirmed (does not protect the account)."""

    __tablename__ = "user_mfa"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    secret_encrypted: Mapped[str] = mapped_column(String(512), nullable=False)
    enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    recovery_code_hashes: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    created_at: Mapped[datetime] = _ts()

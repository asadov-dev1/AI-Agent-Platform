from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

OrgRole = Literal["admin", "developer", "member", "viewer"]
ShareType = Literal["agent", "workflow", "goal", "knowledge"]


class OrgCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    slug: str | None = Field(default=None, min_length=3, max_length=48)


class OrgUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)


class OrgResponse(BaseModel):
    id: int
    name: str
    slug: str
    status: str
    owner_id: int
    role: str
    permissions: list[str]
    require_mfa: bool
    session_max_age_hours: int | None
    created_at: datetime


class OrgDeleteRequest(BaseModel):
    slug: str = Field(max_length=48)
    password: str = Field(min_length=1, max_length=128)


class MemberResponse(BaseModel):
    user_id: int
    username: str
    role: str
    joined_at: datetime


class RoleChangeRequest(BaseModel):
    role: OrgRole


class OwnershipTransferRequest(BaseModel):
    new_owner_id: int = Field(ge=1)
    password: str = Field(min_length=1, max_length=128)


class InviteRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    role: OrgRole = "member"


class InvitationResponse(BaseModel):
    id: int
    organization_id: int
    organization_name: str | None = None
    invitee_user_id: int
    invitee_username: str | None = None
    role: str
    status: str
    expires_at: datetime
    created_at: datetime


class OrgWorkspaceCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=1000)
    visibility: Literal["private", "organization"] = "organization"


class OrgWorkspaceVisibilityRequest(BaseModel):
    visibility: Literal["private", "organization"]


class OrgWorkspaceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str | None
    owner_id: int
    organization_id: int
    visibility: str


class OrgProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=1000)


class OrgProjectResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    workspace_id: int
    name: str
    description: str | None
    owner_id: int


class PolicyUpdateRequest(BaseModel):
    agent_policy_mode: Literal["open", "allowlist"] | None = None
    allowed_agents: list[str] | None = Field(default=None, max_length=200)
    integration_policy_mode: Literal["open", "allowlist"] | None = None
    allowed_integrations: list[str] | None = Field(default=None, max_length=200)


class PolicyResponse(BaseModel):
    agent_policy_mode: str
    allowed_agents: list[str]
    integration_policy_mode: str
    allowed_integrations: list[str]


class SecurityUpdateRequest(BaseModel):
    require_mfa: bool | None = None
    session_max_age_hours: int | None = Field(default=None, ge=1, le=2160)
    clear_session_limit: bool = False


class QuotaUpdateRequest(BaseModel):
    """Omitted field = unchanged is NOT supported: a PUT replaces all
    limits. null / 0 = unlimited."""

    monthly_token_limit: int | None = Field(default=None, ge=0)
    monthly_cost_limit_usd: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=6)
    daily_message_limit: int | None = Field(default=None, ge=0)
    member_daily_message_limit: int | None = Field(default=None, ge=0)


class QuotaResponse(BaseModel):
    monthly_token_limit: int
    monthly_tokens_used: int
    monthly_cost_limit_usd: Decimal
    monthly_cost_used_usd: Decimal
    daily_message_limit: int
    daily_messages_used: int
    member_daily_message_limit: int
    member_daily_messages_used: int | None
    exceeded: str | None


class ShareRequest(BaseModel):
    resource_type: ShareType
    resource_id: int = Field(ge=1)


class SharedResourceResponse(BaseModel):
    resource_type: str
    resource_id: int
    name: str
    description: str | None = None
    shared_by: int
    shared_at: datetime


class AuditEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor_user_id: int | None
    action: str
    resource_type: str | None
    resource_id: str | None
    outcome: str
    ip_address: str | None
    details: dict
    created_at: datetime


class SsoConfigRequest(BaseModel):
    issuer: str = Field(min_length=8, max_length=255)
    client_id: str = Field(min_length=1, max_length=255)
    client_secret: str | None = Field(default=None, min_length=1, max_length=1024)
    allowed_email_domains: list[str] = Field(default_factory=list, max_length=50)
    default_role: OrgRole = "member"
    enabled: bool = False


class SsoConfigResponse(BaseModel):
    issuer: str
    client_id: str
    client_secret_set: bool
    allowed_email_domains: list[str]
    default_role: str
    enabled: bool


class SsoCallbackRequest(BaseModel):
    code: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=1, max_length=512)
    redirect_uri: str = Field(min_length=1, max_length=512)


class MfaSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str


class MfaCodeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=32)


class MfaDisableRequest(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=1, max_length=32)


class MfaStatusResponse(BaseModel):
    enabled: bool
    pending_setup: bool
    recovery_codes_remaining: int
    required_by_organization: bool


class RecoveryCodesResponse(BaseModel):
    recovery_codes: list[str]


class SessionResponse(BaseModel):
    session_id: str
    started_at: datetime
    last_active_at: datetime
    device_id: int | None

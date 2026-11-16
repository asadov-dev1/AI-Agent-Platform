from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.api_scopes import SCOPES


class ApiKeyCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: list[str] = Field(min_length=1, max_length=len(SCOPES))
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)
    rate_limit_per_minute: int | None = Field(default=None, ge=1, le=100_000)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name must not be blank")
        return v

    @field_validator("scopes")
    @classmethod
    def _known_scopes(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - set(SCOPES))
        if unknown:
            raise ValueError(f"unknown scopes: {', '.join(unknown)}")
        return sorted(set(v))


class ApiKeyRotateRequest(BaseModel):
    # How long the OLD key keeps working so deployments can switch over.
    # 0 revokes it immediately.
    grace_hours: int | None = Field(default=None, ge=0, le=168)


class ApiKeyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    key_prefix: str
    scopes: list[str]
    rate_limit_per_minute: int
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None
    rotated_from_id: int | None
    created_at: datetime
    status: str = "active"


class ApiKeyCreatedResponse(ApiKeyResponse):
    # The only time the plaintext key is ever returned.
    key: str


class ApiKeyRotatedResponse(BaseModel):
    new_key: ApiKeyCreatedResponse
    old_key: ApiKeyResponse


class ScopeInfo(BaseModel):
    scope: str
    description: str


class UsageDay(BaseModel):
    date: str
    requests: int
    denied: int
    rate_limited: int


class ApiKeyUsageResponse(BaseModel):
    key_id: int
    days: list[UsageDay]
    ephemeral: bool = True


class PublicMeResponse(BaseModel):
    user_id: int
    username: str
    key_id: int
    key_prefix: str
    name: str
    scopes: list[str]
    rate_limit_per_minute: int
    expires_at: datetime | None
    api_version: str = "v1"


# --- webhooks ---------------------------------------------------------------------------------
from app.core.webhook_events import EVENT_TYPES  # noqa: E402


class WebhookCreateRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)
    event_types: list[str] = Field(min_length=1, max_length=len(EVENT_TYPES) + 1)
    description: str = Field(default="", max_length=200)


class WebhookUpdateRequest(BaseModel):
    url: str | None = Field(default=None, min_length=8, max_length=2048)
    event_types: list[str] | None = Field(default=None, min_length=1, max_length=len(EVENT_TYPES) + 1)
    description: str | None = Field(default=None, max_length=200)
    is_active: bool | None = None


class WebhookResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    url: str
    description: str
    event_types: list[str]
    is_active: bool
    disabled_reason: str | None
    consecutive_failures: int
    secret_hint: str
    created_at: datetime


class WebhookCreatedResponse(WebhookResponse):
    # Shown once, at creation or rotation.
    secret: str


class WebhookDeliveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    endpoint_id: int
    event_id: str
    event_type: str
    status: str
    attempts: int
    next_attempt_at: datetime
    last_status_code: int | None
    last_error: str | None
    last_duration_ms: int | None
    delivered_at: datetime | None
    created_at: datetime


class WebhookEventInfo(BaseModel):
    type: str
    description: str

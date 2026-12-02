from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class AdminUserResponse(BaseModel):
    id: int
    username: str
    role: str
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class AdminUserUpdateRequest(BaseModel):
    role: Literal["user", "admin"] | None = None
    is_active: bool | None = None


class QuotaUpdateRequest(BaseModel):
    """Each field: omit or null = inherit the platform default,
    0 = unlimited, otherwise the limit."""

    monthly_token_limit: int | None = Field(default=None, ge=0, le=10**15)
    monthly_cost_limit_usd: Decimal | None = Field(
        default=None, ge=0, le=Decimal("999999"), decimal_places=6
    )
    daily_message_limit: int | None = Field(default=None, ge=0, le=10**9)


class QuotaStatusResponse(BaseModel):
    monthly_token_limit: int
    monthly_tokens_used: int
    monthly_cost_limit_usd: str
    monthly_cost_used_usd: str
    daily_message_limit: int
    daily_messages_used: int
    month_started_at: datetime
    day_started_at: datetime
    has_override: bool
    exceeded: str | None


class AuditLogResponse(BaseModel):
    id: int
    actor_user_id: int | None
    action: str
    resource_type: str | None
    resource_id: str | None
    outcome: str
    request_id: str | None
    ip_address: str | None
    details: dict
    created_at: datetime

    model_config = {"from_attributes": True}


class MeResponse(BaseModel):
    id: int
    username: str
    role: str
    permissions: list[str]
    created_at: datetime
    must_change_password: bool = False

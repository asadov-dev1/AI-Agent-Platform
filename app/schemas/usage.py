from datetime import datetime
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field


class UsageRecordResponse(BaseModel):
    id: int
    user_id: int
    conversation_id: int | None
    message_id: int | None
    model_id: str
    agent_id: str | None
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cost_usd: str
    created_at: datetime

    model_config = {"from_attributes": True}


class UsageSummary(BaseModel):
    total_messages: int
    total_tokens: int
    total_cost_usd: str

    model_config = {"from_attributes": True}


class UsageCreateRequest(BaseModel):
    conversation_id: int | None = None
    message_id: int | None = None
    model_id: str
    agent_id: str | None = None
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)

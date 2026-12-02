from datetime import datetime

from pydantic import BaseModel, Field


class AgentCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=500)
    system_prompt: str = Field(min_length=10, max_length=8000)
    allowed_tool_ids: list[str] = Field(default_factory=list, max_length=32)
    default_model: str | None = Field(default=None, max_length=128)


class AgentUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    system_prompt: str | None = Field(default=None, min_length=10, max_length=8000)
    allowed_tool_ids: list[str] | None = Field(default=None, max_length=32)
    default_model: str | None = Field(default=None, max_length=128)


class AgentResponse(BaseModel):
    """An agent as its owner (or a moderator) sees it, prompt included."""

    id: int
    agent_ref: str
    owner_id: int
    name: str
    description: str
    system_prompt: str
    marketplace_managed: bool = False
    allowed_tool_ids: list[str]
    default_model: str | None
    visibility: str
    review_status: str
    review_note: str | None
    install_count: int
    created_at: datetime
    updated_at: datetime


class MarketplaceAgentResponse(BaseModel):
    """A published agent as other users see it. The system prompt is
    deliberately not included: it is the author's work, and the listing
    shows what the agent may DO (its tools) instead."""

    id: int
    agent_ref: str
    name: str
    description: str
    allowed_tool_ids: list[str]
    install_count: int
    installed: bool
    is_own: bool


class AgentReviewRequest(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=500)

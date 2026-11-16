from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field


class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1, max_length=8000)

    # Manual overrides (Master Spec Sec. 17: "Implement the architecture
    # for both manual model selection AND automatic model selection";
    # Sec. 22: "User should be able to manually select an agent when
    # appropriate"). When omitted, ChatService falls back to the
    # automatic Adaptive Model Router / Intelligent Agent Selection
    # decision. When provided, the explicit choice wins.
    preferred_model: str | None = Field(default=None, max_length=128)
    preferred_agent_id: str | None = Field(default=None, max_length=64)

    # Project files to attach to this message (ids of files the caller
    # can access). Their extracted text is given to the agent as
    # reference material. The per-message count is also checked against
    # MAX_ATTACHMENTS_PER_MESSAGE by ChatService.
    file_ids: list[Annotated[int, Field(ge=1, le=2_147_483_647)]] = Field(
        default_factory=list, max_length=20
    )


class MessageResponse(BaseModel):
    id: int
    role: str
    content: str
    status: str
    selected_agent_id: str | None = None
    selected_model: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}

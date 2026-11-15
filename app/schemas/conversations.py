from datetime import datetime

from pydantic import BaseModel, Field


class ConversationCreateRequest(BaseModel):
    # Matches the conversations.title column (VARCHAR(255)); without this
    # bound a longer title passed validation and failed in the database.
    title: str | None = Field(default=None, max_length=255)


class ConversationResponse(BaseModel):
    id: int
    title: str | None
    project_id: int | None
    created_at: datetime

    model_config = {"from_attributes": True}
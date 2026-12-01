from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class ConversationCreateRequest(BaseModel):
    # Matches the conversations.title column (VARCHAR(255)); without this
    # bound a longer title passed validation and failed in the database.
    title: str | None = Field(default=None, max_length=255)


class ConversationUpdateRequest(BaseModel):
    """Rename. Surrounding whitespace is stripped; an empty title clears it."""

    model_config = {"extra": "forbid"}

    title: str | None = Field(max_length=255)

    @field_validator("title")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class ConversationResponse(BaseModel):
    id: int
    title: str | None
    project_id: int | None
    created_at: datetime

    model_config = {"from_attributes": True}
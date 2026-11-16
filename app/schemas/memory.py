from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.api.dependencies.params import POSTGRES_INTEGER_MAX

MemoryKind = Literal["fact", "preference", "note", "summary"]


class MemoryCreateRequest(BaseModel):
    content: str = Field(min_length=1, max_length=4000)
    kind: MemoryKind = "note"
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)


class MemorySearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    limit: int = Field(default=5, ge=1, le=20)


class MemoryResponse(BaseModel):
    id: int
    project_id: int | None
    kind: str
    source: str
    content: str
    has_embedding: bool
    created_at: datetime
    last_accessed_at: datetime | None

    @classmethod
    def from_model(cls, memory) -> "MemoryResponse":
        return cls(
            id=memory.id,
            project_id=memory.project_id,
            kind=memory.kind,
            source=memory.source,
            content=memory.content,
            has_embedding=memory.embedding is not None,
            created_at=memory.created_at,
            last_accessed_at=memory.last_accessed_at,
        )


class MemorySearchHit(BaseModel):
    memory: MemoryResponse
    match: str
    score: float

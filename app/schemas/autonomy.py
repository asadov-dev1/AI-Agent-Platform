"""Request/response models for the autonomy control surface (Phase 16)."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.schemas.memory import MemoryResponse


class CrossProjectSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    # The project the knowledge will be used in (excluded from the sources).
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    # Source projects to draw from; each must be accessible to the caller.
    project_ids: list[int] | None = Field(default=None, max_length=12)
    scope: Literal["workspace", "all"] = "workspace"
    limit: int = Field(default=5, ge=1, le=10)
    min_relevance: float = Field(default=0.3, ge=0, le=1)


class ProvenanceSource(BaseModel):
    source_type: str
    source_id: int | None
    source_ref: str | None


class CrossProjectHitResponse(BaseModel):
    memory: MemoryResponse
    relevance: float
    project_id: int
    project_name: str
    workspace_id: int
    sources: list[ProvenanceSource]

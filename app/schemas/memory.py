from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.dependencies.params import POSTGRES_INTEGER_MAX

MemoryKind = Literal["fact", "preference", "note", "summary", "decision", "episode"]
MemoryScope = Literal["user", "project", "workspace", "agent"]
MemoryTier = Literal["short_term", "long_term", "episodic", "semantic"]
MemoryStatus = Literal["active", "superseded", "archived"]
Certainty = Literal["stated", "inferred", "uncertain"]
IdInt = Field(ge=1, le=POSTGRES_INTEGER_MAX)


class MemoryCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=4000)
    kind: MemoryKind = "note"
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    workspace_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    agent_id: str | None = Field(default=None, min_length=1, max_length=64)
    scope: MemoryScope | None = None
    tier: MemoryTier | None = None
    certainty: Certainty | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    expires_at: datetime | None = None


class MemoryUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str | None = Field(default=None, min_length=1, max_length=4000)
    kind: MemoryKind | None = None
    tier: MemoryTier | None = None
    certainty: Certainty | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    expires_at: datetime | None = None
    clear_expiry: bool = False

    @model_validator(mode="after")
    def _something_to_change(self):
        if not self.model_fields_set - {"clear_expiry"} and not self.clear_expiry:
            raise ValueError("Nothing to update")
        return self


class MemoryScopeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: MemoryScope
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    workspace_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    agent_id: str | None = Field(default=None, min_length=1, max_length=64)


class MemorySearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    agent_id: str | None = Field(default=None, min_length=1, max_length=64)
    limit: int = Field(default=5, ge=1, le=20)
    include_graph: bool = True
    kinds: list[MemoryKind] | None = Field(default=None, max_length=6)
    min_certainty: Certainty | None = None


class MemoryResponse(BaseModel):
    id: int
    project_id: int | None
    workspace_id: int | None = None
    agent_id: str | None = None
    scope: str = "user"
    tier: str = "long_term"
    status: str = "active"
    certainty: str = "stated"
    confidence: float = 1.0
    version: int = 1
    superseded_by_id: int | None = None
    expires_at: datetime | None = None
    kind: str
    source: str
    content: str
    has_embedding: bool
    created_at: datetime
    updated_at: datetime | None = None
    last_accessed_at: datetime | None

    @classmethod
    def from_model(cls, memory) -> "MemoryResponse":
        return cls(
            id=memory.id,
            project_id=memory.project_id,
            workspace_id=memory.workspace_id,
            agent_id=memory.agent_id,
            scope=memory.scope,
            tier=memory.tier,
            status=memory.status,
            certainty=memory.certainty,
            confidence=memory.confidence,
            version=memory.version,
            superseded_by_id=memory.superseded_by_id,
            expires_at=memory.expires_at,
            kind=memory.kind,
            source=memory.source,
            content=memory.content,
            has_embedding=memory.embedding is not None,
            created_at=memory.created_at,
            updated_at=memory.updated_at,
            last_accessed_at=memory.last_accessed_at,
        )


class MemorySearchHit(BaseModel):
    memory: MemoryResponse
    match: str
    score: float  # legacy: cosine distance (semantic) / ts_rank (text)
    relevance: float = 0.0  # fused and reranked; higher is better
    freshness: float = 1.0
    confidence: float = 1.0
    matched_by: list[str] = []
    graph_hops: int | None = None


class SourceResponse(BaseModel):
    source_type: str
    source_id: int | None
    source_ref: str | None
    excerpt: str | None
    created_at: datetime


class VersionResponse(BaseModel):
    version: int
    content: str
    kind: str
    certainty: str
    confidence: float
    change_reason: str
    changed_by: str
    created_at: datetime


class LinkedEntity(BaseModel):
    id: int
    name: str
    type: str


class MemoryDetail(BaseModel):
    memory: MemoryResponse
    sources: list[SourceResponse]
    versions: list[VersionResponse]
    entities: list[LinkedEntity]
    open_conflicts: list["ConflictResponse"]


class ConflictResponse(BaseModel):
    id: int
    reason: str
    status: str
    detected_at: datetime
    resolved_at: datetime | None
    first: MemoryResponse | None
    second: MemoryResponse | None


class ConflictResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution: Literal["keep_first", "keep_second", "keep_both", "dismiss"]


class MemorySettingsResponse(BaseModel):
    enabled: bool
    auto_extract: bool
    short_term_ttl_hours: int | None
    episodic_retention_days: int | None
    effective_short_term_ttl_hours: int


class MemorySettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    auto_extract: bool | None = None
    short_term_ttl_hours: int | None = Field(default=None, ge=1, le=24 * 365)
    episodic_retention_days: int | None = Field(default=None, ge=1, le=3650)
    clear_short_term_ttl: bool = False
    clear_episodic_retention: bool = False


class IngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: Literal["goal_run", "research", "conversation", "file", "code_project"]
    source_id: int = Field(ge=1, le=POSTGRES_INTEGER_MAX)


class JobAccepted(BaseModel):
    job_id: int
    status: str


class MemoryOverview(BaseModel):
    memories: int
    by_status: dict[str, int]
    open_conflicts: int
    entities: int
    relations: int


MemoryDetail.model_rebuild()

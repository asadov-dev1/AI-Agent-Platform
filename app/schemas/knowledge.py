from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.schemas.memory import Certainty, MemoryResponse, SourceResponse

EntityType = Literal[
    "person", "organization", "project", "concept", "document", "decision",
    "repository", "technology", "event", "other",
]


class EntityCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=200)
    type: EntityType = "concept"
    description: str = Field(default="", max_length=1000)
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)


class EntityUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=2, max_length=200)
    type: EntityType | None = None
    description: str | None = Field(default=None, max_length=1000)
    status: Literal["active", "archived"] | None = None
    certainty: Certainty | None = None


class RelationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_entity_id: int = Field(ge=1, le=POSTGRES_INTEGER_MAX)
    target_entity_id: int = Field(ge=1, le=POSTGRES_INTEGER_MAX)
    relation_type: str = Field(min_length=2, max_length=48)


class RelationStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["active", "archived"]


class EntityResponse(BaseModel):
    id: int
    project_id: int | None
    type: str
    name: str
    description: str
    status: str
    certainty: str
    confidence: float
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_model(cls, e) -> "EntityResponse":
        return cls(
            id=e.id, project_id=e.project_id, type=e.type, name=e.name, description=e.description,
            status=e.status, certainty=e.certainty, confidence=e.confidence,
            created_at=e.created_at, updated_at=e.updated_at,
        )


class RelationResponse(BaseModel):
    id: int
    source_entity_id: int
    target_entity_id: int
    relation_type: str
    status: str
    certainty: str
    confidence: float

    @classmethod
    def from_model(cls, r) -> "RelationResponse":
        return cls(
            id=r.id, source_entity_id=r.source_entity_id, target_entity_id=r.target_entity_id,
            relation_type=r.relation_type, status=r.status, certainty=r.certainty,
            confidence=r.confidence,
        )


class GraphNode(EntityResponse):
    hops: int = 0


class GraphResponse(BaseModel):
    nodes: list[GraphNode]
    edges: list[RelationResponse]
    truncated: bool


class PathResponse(BaseModel):
    found: bool
    nodes: list[EntityResponse]
    edges: list[RelationResponse]


class EntityDetail(BaseModel):
    entity: EntityResponse
    sources: list[SourceResponse]
    relations: list[RelationResponse]
    neighbours: list[EntityResponse]
    memories: list[MemoryResponse]


class RelationDetail(BaseModel):
    relation: RelationResponse
    sources: list[SourceResponse]

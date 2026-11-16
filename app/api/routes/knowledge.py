"""Knowledge graph: entities, relationships and their provenance.
Strictly per-user; project-scoped entities never surface in another
project's traversals."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.database.session import get_db_session
from app.domain.users.models import User
from app.memory.types import SourceRef
from app.repositories.knowledge_repository import KnowledgeRepository
from app.repositories.memory_repository import MemoryRepository
from app.schemas.knowledge import (
    EntityCreateRequest,
    EntityDetail,
    EntityResponse,
    EntityUpdateRequest,
    GraphNode,
    GraphResponse,
    PathResponse,
    RelationCreateRequest,
    RelationDetail,
    RelationResponse,
    RelationStatusRequest,
)
from app.schemas.memory import MemoryResponse, SourceResponse
from app.services.knowledge_graph_service import KnowledgeGraphService, Subgraph

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])
_settings = get_settings()

IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
IdQuery = Annotated[int, Query(ge=1, le=POSTGRES_INTEGER_MAX)]
_write_limit = rate_limiter("knowledge_write", _settings.rate_limit_chat_per_minute)


def _graph_response(graph: Subgraph) -> GraphResponse:
    return GraphResponse(
        nodes=[
            GraphNode(**EntityResponse.from_model(e).model_dump(), hops=graph.hops.get(e.id, 0))
            for e in graph.nodes.values()
        ],
        edges=[RelationResponse.from_model(r) for r in graph.edges],
        truncated=graph.truncated,
    )


@router.get("/entities", response_model=list[EntityResponse])
async def list_entities(
    q: str | None = Query(default=None, max_length=200),
    type: str | None = Query(
        default=None,
        pattern="^(person|organization|project|concept|document|decision|repository|technology|event|other)$",
    ),
    project_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    status_filter: str = Query(default="active", alias="status", pattern="^(active|archived|all)$"),
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[EntityResponse]:
    rows = await KnowledgeGraphService(session).search_entities(
        current_user.id, q, type=type, project_id=project_id, before_id=before_id, limit=limit,
        status=None if status_filter == "all" else status_filter,
    )
    return [EntityResponse.from_model(e) for e in rows]


@router.post("/entities", response_model=EntityResponse, status_code=status.HTTP_201_CREATED)
async def create_entity(
    payload: EntityCreateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_write_limit),
) -> EntityResponse:
    entity, _created = await KnowledgeGraphService(session).upsert_entity(
        current_user.id, payload.name, type=payload.type, description=payload.description,
        project_id=payload.project_id, certainty="stated", provenance=SourceRef("manual"),
    )
    result = EntityResponse.from_model(entity)
    await session.commit()
    return result


@router.get("/entities/{entity_id}", response_model=EntityDetail)
async def get_entity(
    entity_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> EntityDetail:
    service = KnowledgeGraphService(session)
    entity = await service.get_entity(current_user.id, entity_id)
    repo = KnowledgeRepository(session)
    graph = await service.traverse(current_user.id, [entity.id], depth=1, max_nodes=50)
    memory_ids = await repo.memory_ids_of_entity(entity.id, 20)
    memories = await MemoryRepository(session).get_many_owned(memory_ids, current_user.id)
    return EntityDetail(
        entity=EntityResponse.from_model(entity),
        sources=[
            SourceResponse(
                source_type=s.source_type, source_id=s.source_id, source_ref=s.source_ref,
                excerpt=s.excerpt, created_at=s.created_at,
            )
            for s in await repo.evidence_for(current_user.id, entity_id=entity.id)
        ],
        relations=[RelationResponse.from_model(r) for r in graph.edges
                   if entity.id in (r.source_entity_id, r.target_entity_id)],
        neighbours=[EntityResponse.from_model(e) for e in graph.nodes.values() if e.id != entity.id],
        memories=[MemoryResponse.from_model(m) for m in memories if m.status == "active"],
    )


@router.patch("/entities/{entity_id}", response_model=EntityResponse)
async def update_entity(
    entity_id: IdPath,
    payload: EntityUpdateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_write_limit),
) -> EntityResponse:
    entity = await KnowledgeGraphService(session).update_entity(
        current_user.id, entity_id, name=payload.name, description=payload.description,
        type=payload.type, status=payload.status, certainty=payload.certainty,
    )
    result = EntityResponse.from_model(entity)
    await session.commit()
    return result


@router.delete("/entities/{entity_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entity(
    entity_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    await KnowledgeGraphService(session).delete_entity(current_user.id, entity_id)
    await session.commit()


@router.post("/relations", response_model=RelationResponse, status_code=status.HTTP_201_CREATED)
async def create_relation(
    payload: RelationCreateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_write_limit),
) -> RelationResponse:
    relation, _created = await KnowledgeGraphService(session).add_relation(
        current_user.id, payload.source_entity_id, payload.target_entity_id, payload.relation_type,
        certainty="stated", provenance=SourceRef("manual"),
    )
    result = RelationResponse.from_model(relation)
    await session.commit()
    return result


@router.get("/relations/{relation_id}", response_model=RelationDetail)
async def get_relation(
    relation_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> RelationDetail:
    repo = KnowledgeRepository(session)
    relation = await repo.get_relation(relation_id, current_user.id)
    if relation is None:
        raise NotFoundError("Relation not found")
    return RelationDetail(
        relation=RelationResponse.from_model(relation),
        sources=[
            SourceResponse(
                source_type=s.source_type, source_id=s.source_id, source_ref=s.source_ref,
                excerpt=s.excerpt, created_at=s.created_at,
            )
            for s in await repo.evidence_for(current_user.id, relation_id=relation.id)
        ],
    )


@router.patch("/relations/{relation_id}", response_model=RelationResponse)
async def set_relation_status(
    relation_id: IdPath,
    payload: RelationStatusRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> RelationResponse:
    relation = await KnowledgeGraphService(session).set_relation_status(
        current_user.id, relation_id, payload.status
    )
    result = RelationResponse.from_model(relation)
    await session.commit()
    return result


@router.delete("/relations/{relation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_relation(
    relation_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    await KnowledgeGraphService(session).delete_relation(current_user.id, relation_id)
    await session.commit()


@router.get("/graph", response_model=GraphResponse)
async def graph(
    center_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    depth: int = Query(default=1, ge=1, le=6),
    project_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    relation_type: str | None = Query(default=None, max_length=48),
    limit: int = Query(default=100, ge=1, le=1000),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> GraphResponse:
    """The neighbourhood of ``center_id`` (bounded by depth and node
    limits), or, without a centre, the most recent entities and the
    relationships among them."""
    service = KnowledgeGraphService(session)
    relation_types = [relation_type] if relation_type else None
    if center_id is not None:
        subgraph = await service.traverse(
            current_user.id, [center_id], depth=depth, max_nodes=limit,
            project_id=project_id, relation_types=relation_types,
        )
        if not subgraph.nodes:
            raise NotFoundError("Entity not found")
        return _graph_response(subgraph)
    recent = await service.search_entities(current_user.id, None, project_id=project_id, limit=min(limit, 100))
    overview = Subgraph()
    for entity in recent:
        overview.nodes[entity.id], overview.hops[entity.id] = entity, 0
    overview.edges = [
        e for e in await KnowledgeRepository(session).edges_among(current_user.id, list(overview.nodes))
        if not relation_types or e.relation_type in relation_types
    ]
    overview.truncated = len(recent) >= min(limit, 100)
    return _graph_response(overview)


@router.get("/path", response_model=PathResponse)
async def path(
    from_id: IdQuery,
    to_id: IdQuery,
    max_depth: int = Query(default=3, ge=1, le=6),
    project_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> PathResponse:
    found = await KnowledgeGraphService(session).find_path(
        current_user.id, from_id, to_id, max_depth=max_depth, project_id=project_id
    )
    if found is None:
        return PathResponse(found=False, nodes=[], edges=[])
    return PathResponse(
        found=True,
        nodes=[EntityResponse.from_model(e) for e in found.nodes],
        edges=[RelationResponse.from_model(r) for r in found.edges],
    )

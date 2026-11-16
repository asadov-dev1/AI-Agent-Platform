"""Memory: the user reviews, searches, edits, exports and deletes what the
platform remembers about them, controls its scope and retention, and
resolves contradictions. Strictly per-user."""
from datetime import timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import NotFoundError, ValidationAppError
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.knowledge_repository import KnowledgeRepository
from app.repositories.job_repository import JobRepository
from app.repositories.memory_meta_repository import MemoryMetaRepository
from app.repositories.memory_repository import MemoryRepository
from app.schemas.memory import (
    ConflictResolveRequest,
    ConflictResponse,
    IngestRequest,
    JobAccepted,
    LinkedEntity,
    MemoryCreateRequest,
    MemoryDetail,
    MemoryOverview,
    MemoryResponse,
    MemoryScopeRequest,
    MemorySearchHit,
    MemorySearchRequest,
    MemorySettingsResponse,
    MemorySettingsUpdate,
    MemoryUpdateRequest,
    SourceResponse,
    VersionResponse,
)
from app.services.audit_service import AuditService
from app.services.memory_intelligence_service import (
    MEMORY_CONSOLIDATE_JOB,
    MEMORY_INGEST_JOB,
    MemoryIntelligenceService,
)
from app.services.memory_service import MemoryService
from app.services.knowledge_graph_service import KnowledgeGraphService

router = APIRouter(prefix="/api/v1/memories", tags=["memory"])
_settings = get_settings()

MemoryIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
# Saving and searching each make one embedding call.
_memory_rate_limit = rate_limiter("memory", _settings.rate_limit_chat_per_minute)
# Ingestion and consolidation enqueue model-backed background work.
_memory_job_rate_limit = rate_limiter("memory_jobs", 10)
_export_rate_limit = rate_limiter("memory_export", 5)



async def _conflict_response(session: AsyncSession, conflict, user_id: int) -> ConflictResponse:
    repo = MemoryRepository(session)
    first = await repo.get_owned(conflict.memory_id, user_id)
    second = await repo.get_owned(conflict.other_memory_id, user_id)
    return ConflictResponse(
        id=conflict.id, reason=conflict.reason, status=conflict.status,
        detected_at=conflict.detected_at, resolved_at=conflict.resolved_at,
        first=MemoryResponse.from_model(first) if first else None,
        second=MemoryResponse.from_model(second) if second else None,
    )


@router.get("", response_model=list[MemoryResponse])
async def list_memories(
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=100),
    project_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    kind: str | None = Query(default=None, pattern="^(fact|preference|note|summary|decision|episode)$"),
    scope: str | None = Query(default=None, pattern="^(user|project|workspace|agent)$"),
    tier: str | None = Query(default=None, pattern="^(short_term|long_term|episodic|semantic)$"),
    certainty: str | None = Query(default=None, pattern="^(stated|inferred|uncertain)$"),
    status_filter: str = Query(default="active", alias="status", pattern="^(active|archived|superseded|all)$"),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[MemoryResponse]:
    memories = await MemoryRepository(session).list_page(
        current_user.id, before_id=before_id, limit=limit, project_id=project_id, kind=kind,
        scope=scope, tier=tier, certainty=certainty,
        status=None if status_filter == "all" else status_filter,
    )
    return [MemoryResponse.from_model(m) for m in memories]


@router.post("", response_model=MemoryResponse)
async def create_memory(
    payload: MemoryCreateRequest,
    response: Response,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_memory_rate_limit),
) -> MemoryResponse:
    """201 when stored; 200 with the existing memory when the same text
    is already remembered in that scope."""
    expires_at = payload.expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    memory, created = await MemoryService(session).save(
        current_user.id, payload.content, kind=payload.kind, project_id=payload.project_id,
        workspace_id=payload.workspace_id, agent_id=payload.agent_id, scope=payload.scope,
        tier=payload.tier, certainty=payload.certainty, confidence=payload.confidence,
        expires_at=expires_at,
    )
    result = MemoryResponse.from_model(memory)
    await session.commit()
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return result


@router.post("/search", response_model=list[MemorySearchHit])
async def search_memories(
    payload: MemorySearchRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_memory_rate_limit),
) -> list[MemorySearchHit]:
    hits = await MemoryService(session).search(
        current_user.id, payload.query, project_id=payload.project_id, limit=payload.limit,
        agent_id=payload.agent_id, include_graph=payload.include_graph,
        kinds=tuple(payload.kinds) if payload.kinds else None, min_certainty=payload.min_certainty,
    )
    result = [
        MemorySearchHit(
            memory=MemoryResponse.from_model(h.memory), match=h.match, score=h.score,
            relevance=h.relevance, freshness=h.freshness, confidence=h.confidence,
            matched_by=list(h.matched_by), graph_hops=h.graph_hops,
        )
        for h in hits
    ]
    await session.commit()
    return result


@router.get("/overview", response_model=MemoryOverview)
async def overview(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MemoryOverview:
    by_status = {
        name: await _count_status(session, current_user.id, name)
        for name in ("active", "archived", "superseded")
    }
    stats = await KnowledgeGraphService(session).stats(current_user.id)
    return MemoryOverview(
        memories=sum(by_status.values()), by_status=by_status,
        open_conflicts=await MemoryMetaRepository(session).count_open_conflicts(current_user.id),
        entities=stats["entities"], relations=stats["relations"],
    )


async def _count_status(session: AsyncSession, user_id: int, name: str) -> int:
    from sqlalchemy import func, select

    from app.domain.memory.models import Memory

    return int(
        (await session.execute(
            select(func.count(Memory.id)).where(Memory.user_id == user_id, Memory.status == name)
        )).scalar_one()
    )


@router.get("/stale", response_model=list[MemoryResponse])
async def stale_memories(
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[MemoryResponse]:
    """Memories not updated or recalled for a long time for their tier --
    candidates to refresh or archive. Nothing is changed."""
    rows = await MemoryRepository(session).list_stale(current_user.id, limit=limit)
    return [MemoryResponse.from_model(m) for m in rows]


@router.get("/conflicts", response_model=list[ConflictResponse])
async def list_conflicts(
    status_filter: str = Query(default="open", alias="status", pattern="^(open|resolved|dismissed|all)$"),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ConflictResponse]:
    rows = await MemoryMetaRepository(session).list_conflicts(
        current_user.id, status=None if status_filter == "all" else status_filter, limit=limit
    )
    return [await _conflict_response(session, row, current_user.id) for row in rows]


@router.post("/conflicts/{conflict_id}/resolve", response_model=ConflictResponse)
async def resolve_conflict(
    conflict_id: MemoryIdPath,
    payload: ConflictResolveRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ConflictResponse:
    conflict = await MemoryIntelligenceService(session).resolve_conflict(
        current_user.id, conflict_id, payload.resolution
    )
    await AuditService(session).record(
        "memory.conflict_resolve", actor_user_id=current_user.id, resource_type="memory_conflict",
        resource_id=conflict.id, details={"resolution": payload.resolution},
    )
    result = await _conflict_response(session, conflict, current_user.id)
    await session.commit()
    return result


async def _settings_response(session: AsyncSession, user_id: int) -> MemorySettingsResponse:
    row = await MemoryMetaRepository(session).get_settings(user_id)
    ttl = row.short_term_ttl_hours if row else None
    return MemorySettingsResponse(
        enabled=row.enabled if row else True,
        auto_extract=row.auto_extract if row else True,
        short_term_ttl_hours=ttl,
        episodic_retention_days=row.episodic_retention_days if row else None,
        effective_short_term_ttl_hours=ttl or _settings.memory_short_term_ttl_hours,
    )


@router.get("/settings", response_model=MemorySettingsResponse)
async def get_memory_settings(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MemorySettingsResponse:
    return await _settings_response(session, current_user.id)


@router.put("/settings", response_model=MemorySettingsResponse)
async def update_memory_settings(
    payload: MemorySettingsUpdate,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MemorySettingsResponse:
    from datetime import datetime

    row = await MemoryMetaRepository(session).get_or_create_settings(current_user.id)
    if payload.enabled is not None:
        row.enabled = payload.enabled
    if payload.auto_extract is not None:
        row.auto_extract = payload.auto_extract
    if payload.clear_short_term_ttl:
        row.short_term_ttl_hours = None
    elif payload.short_term_ttl_hours is not None:
        row.short_term_ttl_hours = payload.short_term_ttl_hours
    if payload.clear_episodic_retention:
        row.episodic_retention_days = None
    elif payload.episodic_retention_days is not None:
        row.episodic_retention_days = payload.episodic_retention_days
    row.updated_at = datetime.now(timezone.utc)
    await AuditService(session).record(
        "memory.settings_update", actor_user_id=current_user.id,
        details=payload.model_dump(exclude_unset=True),
    )
    await session.flush()
    result = await _settings_response(session, current_user.id)
    await session.commit()
    return result


@router.post("/ingest", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED)
async def ingest(
    payload: IngestRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_memory_job_rate_limit),
) -> JobAccepted:
    """Learn from a finished goal run, research session, conversation,
    file or repository in the background."""
    if not _settings.enable_long_term_memory:
        raise ValidationAppError("Long-term memory is disabled")
    await MemoryIntelligenceService(session).assert_source_owned(
        current_user.id, payload.source_type, payload.source_id
    )
    job = await JobRepository(session).enqueue(
        MEMORY_INGEST_JOB,
        {"source_type": payload.source_type, "source_id": payload.source_id, "explicit": True},
        current_user.id,
    )
    result = JobAccepted(job_id=job.id, status=job.status)
    await session.commit()
    return result


@router.post("/consolidate", response_model=JobAccepted, status_code=status.HTTP_202_ACCEPTED)
async def consolidate(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_memory_job_rate_limit),
) -> JobAccepted:
    """Archive expired memories, merge duplicates and flag contradictions."""
    job = await JobRepository(session).enqueue(MEMORY_CONSOLIDATE_JOB, {}, current_user.id)
    result = JobAccepted(job_id=job.id, status=job.status)
    await session.commit()
    return result


@router.get("/export")
async def export_memories(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_export_rate_limit),
) -> JSONResponse:
    """Everything remembered about the caller (memories with provenance
    and history, knowledge graph) as a JSON download."""
    data = await MemoryIntelligenceService(session).export_all(current_user.id)
    await AuditService(session).record(
        "memory.export", actor_user_id=current_user.id,
        details={"memories": len(data["memories"]), "entities": len(data["entities"])},
    )
    await session.commit()
    return JSONResponse(
        data, headers={"Content-Disposition": 'attachment; filename="memory-export.json"'}
    )


@router.get("/{memory_id}", response_model=MemoryDetail)
async def get_memory(
    memory_id: MemoryIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MemoryDetail:
    service = MemoryService(session)
    memory = await service.get(current_user.id, memory_id)
    meta = MemoryMetaRepository(session)
    return MemoryDetail(
        memory=MemoryResponse.from_model(memory),
        sources=[
            SourceResponse(
                source_type=s.source_type, source_id=s.source_id, source_ref=s.source_ref,
                excerpt=s.excerpt, created_at=s.created_at,
            )
            for s in await meta.list_sources(memory.id, current_user.id)
        ],
        versions=[
            VersionResponse(
                version=v.version, content=v.content, kind=v.kind, certainty=v.certainty,
                confidence=v.confidence, change_reason=v.change_reason, changed_by=v.changed_by,
                created_at=v.created_at,
            )
            for v in await meta.list_versions(memory.id, current_user.id)
        ],
        entities=[
            LinkedEntity(id=e.id, name=e.name, type=e.type)
            for e in await KnowledgeRepository(session).entities_of_memory(memory.id, current_user.id)
        ],
        open_conflicts=[
            await _conflict_response(session, c, current_user.id)
            for c in await meta.conflicts_for_memory(memory.id, current_user.id)
        ],
    )


@router.patch("/{memory_id}", response_model=MemoryResponse)
async def update_memory(
    memory_id: MemoryIdPath,
    payload: MemoryUpdateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_memory_rate_limit),
) -> MemoryResponse:
    fields = payload.model_fields_set
    expires = payload.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    kwargs: dict = {}
    if payload.clear_expiry:
        kwargs["expires_at"] = None
    elif "expires_at" in fields:
        kwargs["expires_at"] = expires
    memory = await MemoryService(session).update(
        current_user.id, memory_id, content=payload.content, kind=payload.kind, tier=payload.tier,
        certainty=payload.certainty, confidence=payload.confidence, reason="edited by user", **kwargs,
    )
    result = MemoryResponse.from_model(memory)
    await session.commit()
    return result


@router.post("/{memory_id}/confirm", response_model=MemoryResponse)
async def confirm_memory(
    memory_id: MemoryIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MemoryResponse:
    """The user vouches for a memory (uncertain/inferred -> stated)."""
    memory = await MemoryService(session).confirm(current_user.id, memory_id)
    await AuditService(session).record(
        "memory.confirm", actor_user_id=current_user.id, resource_type="memory", resource_id=memory_id
    )
    result = MemoryResponse.from_model(memory)
    await session.commit()
    return result


@router.put("/{memory_id}/scope", response_model=MemoryResponse)
async def change_memory_scope(
    memory_id: MemoryIdPath,
    payload: MemoryScopeRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MemoryResponse:
    memory = await MemoryService(session).change_scope(
        current_user.id, memory_id, scope=payload.scope, project_id=payload.project_id,
        workspace_id=payload.workspace_id, agent_id=payload.agent_id,
    )
    await AuditService(session).record(
        "memory.scope_change", actor_user_id=current_user.id, resource_type="memory",
        resource_id=memory_id, details={"scope": payload.scope},
    )
    result = MemoryResponse.from_model(memory)
    await session.commit()
    return result


@router.post("/{memory_id}/archive", response_model=MemoryResponse)
async def archive_memory(
    memory_id: MemoryIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MemoryResponse:
    memory = await MemoryService(session).set_archived(current_user.id, memory_id, True)
    result = MemoryResponse.from_model(memory)
    await session.commit()
    return result


@router.post("/{memory_id}/restore", response_model=MemoryResponse)
async def restore_memory(
    memory_id: MemoryIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MemoryResponse:
    memory = await MemoryService(session).set_archived(current_user.id, memory_id, False)
    result = MemoryResponse.from_model(memory)
    await session.commit()
    return result


@router.post("/{memory_id}/versions/{version}/restore", response_model=MemoryResponse)
async def restore_memory_version(
    memory_id: MemoryIdPath,
    version: Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)],
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_memory_rate_limit),
) -> MemoryResponse:
    memory = await MemoryService(session).restore_version(current_user.id, memory_id, version)
    result = MemoryResponse.from_model(memory)
    await session.commit()
    return result


@router.delete("/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_memory(
    memory_id: MemoryIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    if not await MemoryRepository(session).delete_owned(memory_id, current_user.id):
        raise NotFoundError("Memory not found")
    await session.commit()


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def delete_all_memories(
    confirm: bool = Query(default=False),
    include_graph: bool = Query(default=True),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Forgets everything about the caller -- memories, their history and
    provenance, and (unless include_graph=false) the knowledge graph.
    Requires ?confirm=true."""
    if not confirm:
        raise ValidationAppError("Pass confirm=true to delete all memories")
    deleted = await MemoryRepository(session).delete_all(current_user.id)
    entities = await KnowledgeRepository(session).delete_all(current_user.id) if include_graph else 0
    await AuditService(session).record(
        "memory.delete_all", actor_user_id=current_user.id,
        details={"deleted": deleted, "entities_deleted": entities},
    )
    await session.commit()

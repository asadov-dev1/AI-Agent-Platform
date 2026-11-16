"""Autonomy control surface (Phase 16): cross-project knowledge, autonomous
projects, agent performance and proactive project insights. Thin routes over
services that reuse the goal-run, memory, approval and evaluation systems."""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.autonomy import CrossProjectHitResponse, CrossProjectSearchRequest, ProvenanceSource
from app.schemas.memory import MemoryResponse
from app.services.cross_project_memory_service import CrossProjectMemoryService

router = APIRouter(prefix="/api/v1/autonomy", tags=["autonomy"])
_settings = get_settings()


@router.post("/knowledge/search", response_model=list[CrossProjectHitResponse])
async def search_cross_project_knowledge(
    payload: CrossProjectSearchRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(rate_limiter("autonomy_knowledge", _settings.rate_limit_chat_per_minute)),
) -> list[CrossProjectHitResponse]:
    """Knowledge from the caller's OTHER projects, with provenance. Only
    projects the caller can still access are searched."""
    hits = await CrossProjectMemoryService(session).search(
        current_user.id,
        payload.query,
        current_project_id=payload.project_id,
        project_ids=payload.project_ids,
        scope=payload.scope,
        limit=payload.limit,
        min_relevance=payload.min_relevance,
    )
    response = [
        CrossProjectHitResponse(
            memory=MemoryResponse.from_model(h.memory),
            relevance=h.relevance,
            project_id=h.project_id,
            project_name=h.project_name,
            workspace_id=h.workspace_id,
            sources=[ProvenanceSource(**s) for s in h.sources],
        )
        for h in hits
    ]
    await session.commit()  # recall marks memories as used
    return response

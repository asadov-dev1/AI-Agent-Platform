"""Autonomy control surface (Phase 16): cross-project knowledge, autonomous
projects, agent performance and proactive project insights. Thin routes over
services that reuse the goal-run, memory, approval and evaluation systems."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.autonomy import (
    AutonomousProjectCreate,
    AutonomousProjectDetail,
    AutonomousProjectResponse,
    AutonomousProjectUpdate,
    CrossProjectHitResponse,
    CrossProjectSearchRequest,
    Insight,
    PerformanceSummary,
    ProvenanceSource,
)
from app.schemas.memory import MemoryResponse
from app.services.autonomy_service import AutonomyService, progress_of
from app.services.agent_performance_service import AgentPerformanceService
from app.services.cross_project_memory_service import CrossProjectMemoryService
from app.services.project_assistant_service import ProjectAssistantService

router = APIRouter(prefix="/api/v1/autonomy", tags=["autonomy"])
_settings = get_settings()

IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
MilestonePath = Annotated[str, Path(pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")]
_write_limit = rate_limiter("autonomy_write", _settings.rate_limit_project_create_per_minute)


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


# --- autonomous projects -----------------------------------------------------


async def _view(service: AutonomyService, project, *, detail: bool = False):
    statuses = await service.run_statuses(project)
    milestones = [{**m, "run_status": statuses.get(m.get("run_id"))} for m in project.milestones]
    data = {
        **{c: getattr(project, c) for c in (
            "id", "project_id", "title", "objective", "status", "budget", "config", "total_tokens",
            "cost_usd", "error", "created_at", "updated_at", "completed_at")},
        "milestones": milestones,
        "progress": progress_of(project.milestones),
    }
    if detail:
        return AutonomousProjectDetail.model_validate({**data, "checkpoints": list(reversed(project.checkpoints))})
    return AutonomousProjectResponse.model_validate(data)


@router.post("/projects", response_model=AutonomousProjectDetail, status_code=status.HTTP_201_CREATED)
async def create_project(
    payload: AutonomousProjectCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_write_limit),
):
    service = AutonomyService(session)
    project = await service.create(current_user.id, payload, request)
    response = await _view(service, project, detail=True)
    await session.commit()
    return response


@router.get("/projects", response_model=list[AutonomousProjectResponse])
async def list_projects(
    before_id: BeforeIdQuery = None,
    limit: int = 20,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    service = AutonomyService(session)
    projects = await service.list(current_user.id, before_id, max(1, min(limit, 50)))
    return [await _view(service, p) for p in projects]


@router.get("/projects/{project_id}", response_model=AutonomousProjectDetail)
async def get_autonomous_project(
    project_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    service = AutonomyService(session)
    return await _view(service, await service.get(project_id, current_user.id), detail=True)


async def _act(session, service, project, *, detail=True):
    response = await _view(service, project, detail=detail)
    await session.commit()
    return response


@router.post("/projects/{project_id}/pause", response_model=AutonomousProjectDetail)
async def pause_autonomous_project(
    project_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_write_limit),
):
    service = AutonomyService(session)
    return await _act(session, service, await service.pause(project_id, current_user.id, request))


@router.post("/projects/{project_id}/resume", response_model=AutonomousProjectDetail)
async def resume_autonomous_project(
    project_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_write_limit),
):
    service = AutonomyService(session)
    return await _act(session, service, await service.resume(project_id, current_user.id, request))


@router.post("/projects/{project_id}/cancel", response_model=AutonomousProjectDetail)
async def cancel_autonomous_project(
    project_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_write_limit),
):
    service = AutonomyService(session)
    return await _act(session, service, await service.cancel(project_id, current_user.id, request))


@router.patch("/projects/{project_id}", response_model=AutonomousProjectDetail)
async def update_autonomous_project_budget(
    project_id: IdPath, payload: AutonomousProjectUpdate, request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_write_limit),
):
    service = AutonomyService(session)
    return await _act(session, service, await service.update_budget(project_id, current_user.id, payload.budget, request))


@router.post("/projects/{project_id}/milestones/{milestone_id}/{action}", response_model=AutonomousProjectDetail)
async def milestone_action(
    project_id: IdPath, milestone_id: MilestonePath, action: Annotated[str, Path(pattern="^(approve|reject|retry|skip)$")],
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(_write_limit),
):
    service = AutonomyService(session)
    if action in ("approve", "reject"):
        project = await service.decide_milestone(project_id, current_user.id, milestone_id, action == "approve", request)
    elif action == "retry":
        project = await service.retry_milestone(project_id, current_user.id, milestone_id, request)
    else:
        project = await service.skip_milestone(project_id, current_user.id, milestone_id, request)
    return await _act(session, service, project)


# --- performance and proactive insights ----------------------------------------


@router.get("/performance", response_model=PerformanceSummary)
async def agent_performance(
    days: Annotated[int, Query(ge=1, le=90)] = 30,
    project_id: Annotated[int | None, Query(ge=1, le=POSTGRES_INTEGER_MAX)] = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Measured quality, completion, reliability, cost and latency of the
    caller's own goal runs, per agent and per model."""
    if project_id is not None:
        from app.core.exceptions import NotFoundError
        from app.repositories.workspace_repository import ProjectMemberRepository

        if await ProjectMemberRepository(session).get(project_id, current_user.id) is None:
            raise NotFoundError("Project not found")
    return await AgentPerformanceService(session).summary(current_user.id, days, project_id)


@router.get("/insights", response_model=list[Insight])
async def project_insights(
    project_id: Annotated[int | None, Query(ge=1, le=POSTGRES_INTEGER_MAX)] = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Blockers, unmet requirements, risks and next actions detected from
    the caller's authorized project context."""
    return await ProjectAssistantService(session).insights(current_user.id, project_id)

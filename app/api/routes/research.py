"""Research Lab: start, follow, update, search and export research.

Execution is a goal run; approve/edit the plan, pause, resume, retry and
cancel with the /api/v1/workflow-runs/{run_id}/... endpoints.
"""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.database.session import get_db_session
from app.domain.research.models import CLAIM_STATUSES, ResearchSession
from app.domain.workflows.models import WorkflowRun
from app.repositories.research_repository import ResearchRepository
from app.research.report import build_document
from app.schemas.research import (
    ClaimResponse,
    ResearchCreateRequest,
    ResearchDetail,
    ResearchRenameRequest,
    ResearchRunInfo,
    ResearchSummary,
    ResearchUpdateRequest,
    SourceDetail,
    SourceResponse,
)
from app.domain.users.models import User
from app.services.research_service import ResearchService

router = APIRouter(prefix="/api/v1/research", tags=["research"])
_settings = get_settings()

IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
SearchQuery = Annotated[str | None, Query(min_length=2, max_length=200)]


def _summary(research: ResearchSession, run: WorkflowRun | None, source_count: int) -> dict:
    return {
        "id": research.id,
        "title": research.title,
        "question": research.question,
        "project_id": research.project_id,
        "parent_id": research.parent_id,
        "run_id": research.run_id,
        "depth": research.depth,
        "status": run.status if run is not None else "unknown",
        "report_status": research.report_status,
        "source_count": source_count,
        "total_tokens": run.total_tokens if run is not None else 0,
        "cost_usd": run.cost_usd if run is not None else "0.000000",
        "created_at": research.created_at,
        "updated_at": research.updated_at,
        "report_generated_at": research.report_generated_at,
    }


@router.post("", response_model=ResearchSummary, status_code=status.HTTP_202_ACCEPTED)
async def start_research(
    payload: ResearchCreateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(rate_limiter("research_create", _settings.rate_limit_workflow_run_per_minute)),
) -> ResearchSummary:
    service = ResearchService(session)
    research = await service.create(current_user.id, payload, request)
    _, run = await service.get_with_run(research.id, current_user.id)
    response = ResearchSummary(**_summary(research, run, await ResearchRepository(session).count_sources(research.id)))
    await session.commit()
    return response


@router.get("", response_model=list[ResearchSummary])
async def list_research(
    q: SearchQuery = None,
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ResearchSummary]:
    repo = ResearchRepository(session)
    rows = await repo.list_owned(current_user.id, before_id, limit, q)
    counts = await repo.source_counts([r.id for r, _ in rows])
    return [ResearchSummary(**_summary(r, run, counts.get(r.id, 0))) for r, run in rows]


# Library endpoints are declared before /{research_id} so "sources" and
# "claims" are never parsed as ids.
@router.get("/sources", response_model=list[SourceResponse])
async def search_sources(
    q: SearchQuery = None,
    research_id: Annotated[int | None, Query(ge=1, le=POSTGRES_INTEGER_MAX)] = None,
    domain: Annotated[str | None, Query(min_length=3, max_length=255)] = None,
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[SourceResponse]:
    """The user's source library across all their research; ``q`` is a
    full-text search over titles, snippets and stored page text."""
    rows = await ResearchRepository(session).search_sources(
        current_user.id, q=q, research_id=research_id, domain=domain, before_id=before_id, limit=limit
    )
    return [SourceResponse.model_validate(r) for r in rows]


@router.get("/sources/{source_id}", response_model=SourceDetail)
async def get_source(
    source_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SourceDetail:
    from sqlalchemy import select

    from app.domain.research.models import ResearchSource

    row = (
        await session.execute(
            select(ResearchSource).where(
                ResearchSource.id == source_id, ResearchSource.owner_id == current_user.id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise NotFoundError("Source not found")
    return SourceDetail.model_validate(row)


@router.get("/claims", response_model=list[ClaimResponse])
async def search_claims(
    q: SearchQuery = None,
    research_id: Annotated[int | None, Query(ge=1, le=POSTGRES_INTEGER_MAX)] = None,
    claim_status: Annotated[Literal[CLAIM_STATUSES] | None, Query(alias="status")] = None,  # type: ignore[valid-type]
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ClaimResponse]:
    rows = await ResearchRepository(session).search_claims(
        current_user.id, q=q, research_id=research_id, status=claim_status, before_id=before_id, limit=limit
    )
    return [ClaimResponse.model_validate(r) for r in rows]


@router.get("/{research_id}", response_model=ResearchDetail)
async def get_research(
    research_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ResearchDetail:
    service = ResearchService(session)
    research, run = await service.get_with_run(research_id, current_user.id)
    count = await ResearchRepository(session).count_sources(research.id)
    return ResearchDetail(
        **_summary(research, run, count),
        subquestions=research.subquestions or [],
        report=research.report,
        document=(
            [{"kind": b.kind, "text": b.text} for b in build_document(research.report)]
            if research.report
            else None
        ),
        report_error=research.report_error,
        run=ResearchRunInfo(
            status=run.status,
            error=run.error,
            definition=run.definition,
            step_results=run.step_results,
            decisions=run.decisions,
            config=run.config,
            budget=run.budget,
            deadline_at=run.deadline_at,
            attempt=run.attempt,
            pause_requested=run.pause_requested,
            started_at=run.started_at,
            completed_at=run.completed_at,
        )
        if run is not None
        else None,
    )


@router.get("/{research_id}/sources", response_model=list[SourceResponse])
async def list_research_sources(
    research_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[SourceResponse]:
    """Sources collected so far (live while the run is collecting)."""
    await ResearchService(session).get(research_id, current_user.id)
    rows = await ResearchRepository(session).list_sources(research_id, current_user.id)
    return [SourceResponse.model_validate(r) for r in rows]


@router.get("/{research_id}/claims", response_model=list[ClaimResponse])
async def list_research_claims(
    research_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ClaimResponse]:
    await ResearchService(session).get(research_id, current_user.id)
    rows = await ResearchRepository(session).list_claims(research_id, current_user.id)
    return [ClaimResponse.model_validate(r) for r in rows]


@router.patch("/{research_id}", response_model=ResearchSummary)
async def rename_research(
    research_id: IdPath,
    payload: ResearchRenameRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ResearchSummary:
    service = ResearchService(session)
    await service.rename(research_id, current_user.id, payload.title)
    research, run = await service.get_with_run(research_id, current_user.id)
    response = ResearchSummary(**_summary(research, run, await ResearchRepository(session).count_sources(research.id)))
    await session.commit()
    return response


@router.post("/{research_id}/update", response_model=ResearchSummary, status_code=status.HTTP_202_ACCEPTED)
async def update_research(
    research_id: IdPath,
    payload: ResearchUpdateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(rate_limiter("research_create", _settings.rate_limit_workflow_run_per_minute)),
) -> ResearchSummary:
    """Starts a new research that continues this finished one."""
    service = ResearchService(session)
    created = await service.update_research(research_id, current_user.id, payload, request)
    research, run = await service.get_with_run(created.id, current_user.id)
    response = ResearchSummary(**_summary(research, run, await ResearchRepository(session).count_sources(research.id)))
    await session.commit()
    return response


@router.get("/{research_id}/export")
async def export_research(
    research_id: IdPath,
    request: Request,
    format: Literal["md", "docx", "pdf"] = "md",
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    content, media_type, filename = await ResearchService(session).export(
        research_id, current_user.id, format, request
    )
    await session.commit()
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete("/{research_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_research(
    research_id: IdPath,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    await ResearchService(session).delete(research_id, current_user.id, request)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

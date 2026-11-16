"""Evaluation suites, benchmark runs and the per-suite leaderboard."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.evaluation_repository import EvaluationRepository
from app.schemas.evaluations import (
    EvaluationRunRequest,
    EvaluationRunResponse,
    LeaderboardEntry,
    SuiteCreateRequest,
    SuiteResponse,
    SuiteUpdateRequest,
)
from app.services.evaluation_service import EvaluationService

router = APIRouter(prefix="/api/v1/evaluations", tags=["evaluations"])
_settings = get_settings()

IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


@router.post("/suites", response_model=SuiteResponse, status_code=status.HTTP_201_CREATED)
async def create_suite(
    payload: SuiteCreateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("evaluation_suite_create", _settings.rate_limit_project_create_per_minute)
    ),
) -> SuiteResponse:
    suite = await EvaluationService(session).create_suite(current_user.id, payload)
    response = SuiteResponse.model_validate(suite)
    await session.commit()
    return response


@router.get("/suites", response_model=list[SuiteResponse])
async def list_suites(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[SuiteResponse]:
    suites = await EvaluationRepository(session).list_suites(current_user.id)
    return [SuiteResponse.model_validate(s) for s in suites]


@router.get("/suites/{suite_id}", response_model=SuiteResponse)
async def get_suite(
    suite_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SuiteResponse:
    return SuiteResponse.model_validate(
        await EvaluationService(session).get_suite(suite_id, current_user.id)
    )


@router.patch("/suites/{suite_id}", response_model=SuiteResponse)
async def update_suite(
    suite_id: IdPath,
    payload: SuiteUpdateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SuiteResponse:
    suite = await EvaluationService(session).update_suite(suite_id, current_user.id, payload)
    response = SuiteResponse.model_validate(suite)
    await session.commit()
    return response


@router.delete("/suites/{suite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_suite(
    suite_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    await EvaluationService(session).delete_suite(suite_id, current_user.id)
    await session.commit()


@router.post(
    "/suites/{suite_id}/runs",
    response_model=EvaluationRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_run(
    suite_id: IdPath,
    payload: EvaluationRunRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("evaluation_run", _settings.rate_limit_evaluation_run_per_minute)
    ),
) -> EvaluationRunResponse:
    service = EvaluationService(session)
    run = await service.start_run(
        suite_id, current_user.id, agent_id=payload.agent_id, model=payload.model, request=request
    )
    response = EvaluationRunResponse.model_validate(await service.get_run(run.id, current_user.id))
    await session.commit()
    return response


@router.get("/suites/{suite_id}/leaderboard", response_model=list[LeaderboardEntry])
async def suite_leaderboard(
    suite_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[LeaderboardEntry]:
    """Benchmark: the best completed run of each agent/model pair."""
    entries = await EvaluationService(session).leaderboard(suite_id, current_user.id)
    return [LeaderboardEntry(**entry) for entry in entries]


@router.get("/runs", response_model=list[EvaluationRunResponse])
async def list_runs(
    suite_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[EvaluationRunResponse]:
    runs = await EvaluationRepository(session).list_runs(
        current_user.id, suite_id, before_id, limit
    )
    return [EvaluationRunResponse.model_validate(r) for r in runs]


@router.get("/runs/{run_id}", response_model=EvaluationRunResponse)
async def get_run(
    run_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> EvaluationRunResponse:
    return EvaluationRunResponse.model_validate(
        await EvaluationService(session).get_run(run_id, current_user.id)
    )


@router.post("/runs/{run_id}/cancel", response_model=EvaluationRunResponse)
async def cancel_run(
    run_id: IdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> EvaluationRunResponse:
    run = await EvaluationService(session).cancel_run(run_id, current_user.id)
    response = EvaluationRunResponse.model_validate(run)
    await session.commit()
    return response

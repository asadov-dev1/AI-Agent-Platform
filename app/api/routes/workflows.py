"""Workflows: CRUD, start a run, follow and cancel runs."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.cache.idempotency import IdempotencyKeyHeader, IdempotentRequest
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.workflow_repository import WorkflowRepository
from app.schemas.workflows import (
    GoalRunRequest,
    PlanDecisionRequest,
    PlanEditRequest,
    RunRetryRequest,
    WebhookPayload,
    WebhookSecretResponse,
    WorkflowCreateRequest,
    WorkflowEventRequest,
    WorkflowResponse,
    WorkflowRunRequest,
    WorkflowRunResponse,
    WorkflowTemplateItem,
    WorkflowUpdateRequest,
)
from app.services.workflow_service import WorkflowService

router = APIRouter(prefix="/api/v1/workflows", tags=["workflows"])
webhook_router = APIRouter(prefix="/api/v1/webhooks", tags=["workflows"])
runs_router = APIRouter(prefix="/api/v1/workflow-runs", tags=["workflows"])
_settings = get_settings()

WorkflowIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
RunIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


@router.post("", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
async def create_workflow(
    payload: WorkflowCreateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("workflow_create", _settings.rate_limit_project_create_per_minute)
    ),
) -> WorkflowResponse:
    service = WorkflowService(session)
    workflow = await service.create(current_user.id, payload)
    await session.flush()
    response = WorkflowResponse.model_validate(await service.get(workflow.id, current_user.id))
    await session.commit()
    return response


@router.get("", response_model=list[WorkflowResponse])
async def list_workflows(
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[WorkflowResponse]:
    workflows = await WorkflowRepository(session).list_owned(current_user.id, before_id, limit)
    return [WorkflowResponse.model_validate(w) for w in workflows]


@router.get("/templates", response_model=list[WorkflowTemplateItem])
async def list_templates(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[WorkflowTemplateItem]:
    return [WorkflowTemplateItem(**t) for t in await WorkflowService(session).list_templates(current_user.id)]


@router.post("/templates/{key}/instantiate", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
async def instantiate_template(
    key: Annotated[str, Path(min_length=1, max_length=64)],
    name: Annotated[str | None, Query(max_length=120)] = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkflowResponse:
    workflow = await WorkflowService(session).instantiate_template(key, current_user.id, name)
    response = WorkflowResponse.model_validate(workflow)
    await session.commit()
    return response


@router.post("/events", response_model=list[WorkflowRunResponse], status_code=status.HTTP_202_ACCEPTED)
async def emit_event(
    payload: WorkflowEventRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("workflow_run", _settings.rate_limit_workflow_run_per_minute)
    ),
) -> list[WorkflowRunResponse]:
    """Starts every enabled workflow of yours triggered by this event name."""
    runs = await WorkflowService(session).emit_event(current_user.id, payload.name, payload.input)
    response = [WorkflowRunResponse.model_validate(r) for r in runs]
    await session.commit()
    return response


@router.get("/{workflow_id}", response_model=WorkflowResponse)
async def get_workflow(
    workflow_id: WorkflowIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkflowResponse:
    return WorkflowResponse.model_validate(
        await WorkflowService(session).get(workflow_id, current_user.id)
    )


@router.patch("/{workflow_id}", response_model=WorkflowResponse)
async def update_workflow(
    workflow_id: WorkflowIdPath,
    payload: WorkflowUpdateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkflowResponse:
    workflow = await WorkflowService(session).update(workflow_id, current_user.id, payload)
    response = WorkflowResponse.model_validate(workflow)
    await session.commit()
    return response


@router.delete("/{workflow_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workflow(
    workflow_id: WorkflowIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    await WorkflowService(session).delete(workflow_id, current_user.id)
    await session.commit()


@router.post(
    "/{workflow_id}/runs", response_model=WorkflowRunResponse, status_code=status.HTTP_202_ACCEPTED
)
async def run_workflow(
    workflow_id: WorkflowIdPath,
    payload: WorkflowRunRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("workflow_run", _settings.rate_limit_workflow_run_per_minute)
    ),
    idempotency_key: IdempotencyKeyHeader = None,
) -> WorkflowRunResponse:
    """Queues a run. 202: it executes in the background; poll the run.
    With an ``Idempotency-Key`` a retry returns the first run, not a new one."""
    guard = IdempotentRequest(idempotency_key, user_id=current_user.id,
                              operation=f"workflow_run:{workflow_id}", payload=payload.model_dump())
    if (replay := await guard.begin()) is not None:
        return WorkflowRunResponse.model_validate(replay)
    try:
        service = WorkflowService(session)
        workflow = await service.get(workflow_id, current_user.id)
        run = await service.start_run(
            workflow, run_input=payload.input, trigger="manual", request=request
        )
        response = WorkflowRunResponse.model_validate(await service.get_run(run.id, current_user.id))
        await session.commit()
    except BaseException:
        await guard.release()
        raise
    await guard.complete(response.model_dump(mode="json"))
    return response


@router.post("/{workflow_id}/duplicate", response_model=WorkflowResponse, status_code=status.HTTP_201_CREATED)
async def duplicate_workflow(
    workflow_id: WorkflowIdPath,
    name: Annotated[str | None, Query(max_length=120)] = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkflowResponse:
    workflow = await WorkflowService(session).duplicate(workflow_id, current_user.id, name)
    response = WorkflowResponse.model_validate(workflow)
    await session.commit()
    return response


@router.post("/{workflow_id}/webhook", response_model=WebhookSecretResponse)
async def rotate_webhook(
    workflow_id: WorkflowIdPath,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WebhookSecretResponse:
    """Creates or rotates the webhook secret. It is shown once."""
    secret = await WorkflowService(session).rotate_webhook(workflow_id, current_user.id, request)
    await session.commit()
    return WebhookSecretResponse(url_path=f"/api/v1/webhooks/workflows/{secret}", secret=secret)


@router.delete("/{workflow_id}/webhook", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_webhook(
    workflow_id: WorkflowIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    await WorkflowService(session).revoke_webhook(workflow_id, current_user.id)
    await session.commit()


@webhook_router.post("/workflows/{secret}", status_code=status.HTTP_202_ACCEPTED)
async def trigger_webhook(
    secret: Annotated[str, Path(min_length=20, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")],
    request: Request,
    payload: WebhookPayload | None = None,
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("workflow_webhook", _settings.rate_limit_workflow_run_per_minute)
    ),
) -> dict:
    """Unauthenticated by design: the unguessable secret authorises the
    call (stored only as a hash). Per-IP rate limited; input is capped."""
    run = await WorkflowService(session).run_from_webhook(
        secret, payload.input if payload else "", request
    )
    run_id = run.id
    await session.commit()
    return {"run_id": run_id, "status": "queued"}


@runs_router.post("/goal", response_model=WorkflowRunResponse, status_code=status.HTTP_202_ACCEPTED)
async def start_goal_run(
    payload: GoalRunRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("workflow_run", _settings.rate_limit_workflow_run_per_minute)
    ),
    idempotency_key: IdempotencyKeyHeader = None,
) -> WorkflowRunResponse:
    """Queues an autonomous run for a goal: it is planned, delegated,
    reviewed and executed in the background within the given budget.
    With an ``Idempotency-Key`` a retry returns the first run, not a new one."""
    guard = IdempotentRequest(idempotency_key, user_id=current_user.id,
                              operation="goal_run", payload=payload.model_dump())
    if (replay := await guard.begin()) is not None:
        return WorkflowRunResponse.model_validate(replay)
    try:
        service = WorkflowService(session)
        run = await service.start_goal_run(current_user.id, payload, request)
        response = WorkflowRunResponse.model_validate(await service.get_run(run.id, current_user.id))
        await session.commit()
    except BaseException:
        await guard.release()
        raise
    await guard.complete(response.model_dump(mode="json"))
    return response


@runs_router.get("", response_model=list[WorkflowRunResponse])
async def list_runs(
    workflow_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    trigger: Literal["manual", "schedule", "goal"] | None = None,
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[WorkflowRunResponse]:
    runs = await WorkflowRepository(session).list_runs(
        current_user.id, workflow_id, before_id, limit, trigger
    )
    return [WorkflowRunResponse.model_validate(r) for r in runs]


@runs_router.get("/{run_id}", response_model=WorkflowRunResponse)
async def get_run(
    run_id: RunIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkflowRunResponse:
    return WorkflowRunResponse.model_validate(
        await WorkflowService(session).get_run(run_id, current_user.id)
    )


@runs_router.post("/{run_id}/retry", response_model=WorkflowRunResponse, status_code=status.HTTP_202_ACCEPTED)
async def retry_run(
    run_id: RunIdPath,
    request: Request,
    payload: RunRetryRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("workflow_run", _settings.rate_limit_workflow_run_per_minute)
    ),
) -> WorkflowRunResponse:
    """Re-queues a failed run; completed steps are kept, not re-executed.
    A goal run may be given a fresh budget."""
    budget = payload.budget.model_dump(exclude_none=True) if payload and payload.budget else None
    run = await WorkflowService(session).retry_run(run_id, current_user.id, request, budget)
    response = WorkflowRunResponse.model_validate(run)
    await session.commit()
    return response


@runs_router.post("/{run_id}/cancel", response_model=WorkflowRunResponse)
async def cancel_run(
    run_id: RunIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkflowRunResponse:
    run = await WorkflowService(session).cancel_run(run_id, current_user.id)
    response = WorkflowRunResponse.model_validate(run)
    await session.commit()
    return response


async def _respond(session: AsyncSession, run) -> WorkflowRunResponse:
    response = WorkflowRunResponse.model_validate(run)
    await session.commit()
    return response


@runs_router.put("/{run_id}/plan", response_model=WorkflowRunResponse)
async def edit_plan(
    run_id: RunIdPath,
    payload: PlanEditRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkflowRunResponse:
    """Replaces the plan of a goal run that awaits approval (validated
    like a stored workflow). A fresh approval request is issued."""
    run = await WorkflowService(session).edit_plan(run_id, current_user.id, payload.definition, request)
    return await _respond(session, run)


@runs_router.post("/{run_id}/plan/approve", response_model=WorkflowRunResponse, status_code=status.HTTP_202_ACCEPTED)
async def approve_plan(
    run_id: RunIdPath,
    request: Request,
    payload: PlanDecisionRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("workflow_run", _settings.rate_limit_workflow_run_per_minute)
    ),
) -> WorkflowRunResponse:
    run = await WorkflowService(session).decide_plan(
        run_id, current_user.id, True, payload.reason if payload else None, request
    )
    return await _respond(session, run)


@runs_router.post("/{run_id}/plan/reject", response_model=WorkflowRunResponse)
async def reject_plan(
    run_id: RunIdPath,
    request: Request,
    payload: PlanDecisionRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkflowRunResponse:
    run = await WorkflowService(session).decide_plan(
        run_id, current_user.id, False, payload.reason if payload else None, request
    )
    return await _respond(session, run)


@runs_router.post("/{run_id}/pause", response_model=WorkflowRunResponse, status_code=status.HTTP_202_ACCEPTED)
async def pause_run(
    run_id: RunIdPath,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkflowRunResponse:
    """Parks a goal run: immediately if queued, at the next safe point
    (steps in flight finish and are kept) if running."""
    return await _respond(session, await WorkflowService(session).pause_run(run_id, current_user.id, request))


@runs_router.post("/{run_id}/resume", response_model=WorkflowRunResponse, status_code=status.HTTP_202_ACCEPTED)
async def resume_run(
    run_id: RunIdPath,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("workflow_run", _settings.rate_limit_workflow_run_per_minute)
    ),
) -> WorkflowRunResponse:
    return await _respond(session, await WorkflowService(session).resume_run(run_id, current_user.id, request))

"""Side-effecting tool operations recorded for idempotency, and the owner's
reconciliation of uncertain ones (app/services/tool_operation_service.py).
Interactive login only: not part of the API-key surface, so a leaked key
can never settle whether a side effect happened."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.cache.idempotency import IdempotencyKeyHeader
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.tool_operations import (
    ToolOperationDetailResponse,
    ToolOperationResolveRequest,
    ToolOperationResponse,
)
from app.services.audit_service import AuditService
from app.services.tool_operation_service import DecisionResult, ToolOperationService, to_detail, to_response

router = APIRouter(prefix="/api/v1/tool-operations", tags=["tool-operations"])

OperationIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


@router.get("", response_model=list[ToolOperationResponse])
async def list_tool_operations(
    status: str | None = Query(default=None, pattern="^(pending|executing|completed|failed|uncertain)$"),
    workflow_run_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    execution_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ToolOperationResponse]:
    operations = await ToolOperationService(session).list_page(
        current_user.id, status=status, workflow_run_id=workflow_run_id, execution_id=execution_id,
        before_id=before_id, limit=limit,
    )
    return [to_response(o) for o in operations]


@router.get("/{operation_id}", response_model=ToolOperationDetailResponse)
async def get_tool_operation(
    operation_id: OperationIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ToolOperationDetailResponse:
    operation, decisions = await ToolOperationService(session).detail(operation_id, current_user.id)
    return to_detail(operation, decisions)


async def _audited(session: AsyncSession, result: DecisionResult, action: str, user: User,
                   request: Request) -> ToolOperationDetailResponse:
    """Audits a new decision in its own transaction; a replayed request
    recorded nothing new and is not audited again."""
    operation, decision = result.operation, result.decision
    if not result.replayed:
        await AuditService(session).record(
            action,
            actor_user_id=user.id,
            resource_type="tool_operation",
            resource_id=operation.id,
            details={
                "decision_id": decision.id,
                "actor": decision.actor,
                "outcome": decision.outcome,
                "verified": decision.verified,
                "episode": decision.episode,
                "status": operation.status,
                "resolution": operation.resolution,
                "tool_id": operation.tool_id,
                "workflow_run_id": operation.workflow_run_id,
                "execution_id": operation.execution_id,
                "note": decision.note,
            },
            request=request,
        )
    response = to_detail(operation, result.decisions)
    await session.commit()
    return response


@router.post(
    "/{operation_id}/resolve",
    response_model=ToolOperationDetailResponse,
    dependencies=[Depends(rate_limiter("tool_operation_decide", 30))],
)
async def resolve_tool_operation(
    operation_id: OperationIdPath,
    payload: ToolOperationResolveRequest,
    request: Request,
    idempotency_key: IdempotencyKeyHeader = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ToolOperationDetailResponse:
    result = await ToolOperationService(session).resolve(
        operation_id, current_user.id, payload.canonical, note=payload.note, request_key=idempotency_key,
    )
    return await _audited(session, result, "tool_operation.resolved", current_user, request)


@router.post(
    "/{operation_id}/reconcile",
    response_model=ToolOperationDetailResponse,
    dependencies=[Depends(rate_limiter("tool_operation_reconcile", 10))],
)
async def reconcile_tool_operation(
    operation_id: OperationIdPath,
    request: Request,
    idempotency_key: IdempotencyKeyHeader = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ToolOperationDetailResponse:
    result = await ToolOperationService(session).reconcile(
        operation_id, current_user.id, request_key=idempotency_key,
    )
    return await _audited(session, result, "tool_operation.reconciled", current_user, request)

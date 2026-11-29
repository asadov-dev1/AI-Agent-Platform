"""Side-effecting tool operations recorded for idempotency, and the owner's
reconciliation of uncertain ones (app/services/tool_operation_service.py).
Interactive login only: not part of the API-key surface."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.tool_operations import ToolOperationResolveRequest, ToolOperationResponse
from app.services.audit_service import AuditService
from app.services.tool_operation_service import ToolOperationService, to_response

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


@router.post("/{operation_id}/resolve", response_model=ToolOperationResponse)
async def resolve_tool_operation(
    operation_id: OperationIdPath,
    payload: ToolOperationResolveRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ToolOperationResponse:
    operation = await ToolOperationService(session).resolve(operation_id, current_user.id, payload.outcome)
    await AuditService(session).record(
        "tool_operation.resolved",
        actor_user_id=current_user.id,
        resource_type="tool_operation",
        resource_id=operation_id,
        details={
            "outcome": payload.outcome,
            "tool_id": operation.tool_id,
            "workflow_run_id": operation.workflow_run_id,
            "execution_id": operation.execution_id,
            "note": payload.note,
        },
        request=request,
    )
    response = to_response(operation)
    await session.commit()
    return response

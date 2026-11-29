"""Human-in-the-loop approvals: the owner of an execution decides
whether a pending tool call may run. See app/workers/approval_gate.py."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.core.event_payload_sanitizer import sanitize_event_payload
from app.core.exceptions import ConflictError, NotFoundError
from app.database.session import get_db_session
from app.domain.approvals.models import ApprovalStatus
from app.domain.users.models import User
from app.repositories.approval_repository import ApprovalRepository
from app.schemas.approvals import ApprovalDecisionRequest, ApprovalResponse
from app.services.audit_service import AuditService
from app.services.workflow_service import WorkflowService
from app.workers.goal_support import PLAN_APPROVAL_TOOL, STEP_APPROVAL_TOOL

router = APIRouter(prefix="/api/v1/approvals", tags=["approvals"])

ApprovalIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


def _response(approval) -> ApprovalResponse:
    response = ApprovalResponse.model_validate(approval)
    # Arguments were produced by a model; scrub credential-shaped values
    # before they are shown, exactly like execution event payloads.
    response.arguments = sanitize_event_payload("approval", approval.arguments)
    return response


@router.get("", response_model=list[ApprovalResponse])
async def list_approvals(
    status: str | None = Query(default=None, pattern="^(pending|approved|rejected|expired)$"),
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ApprovalResponse]:
    approvals = await ApprovalRepository(session).list_page(
        current_user.id, status=status, before_id=before_id, limit=limit
    )
    return [_response(a) for a in approvals]


async def _decide(
    approval_id: int,
    decision: str,
    payload: ApprovalDecisionRequest | None,
    request: Request,
    user: User,
    session: AsyncSession,
) -> ApprovalResponse:
    repo = ApprovalRepository(session)
    # Ownership first: someone else's approval is a 404, never a 409.
    if await repo.get_owned(approval_id, user.id) is None:
        raise NotFoundError("Approval not found")
    reason = payload.reason if payload else None
    if not await repo.decide(approval_id, user.id, decision, reason):
        raise ConflictError("This approval was already decided or has expired")
    approval = await repo.get_owned(approval_id, user.id)
    if approval.tool_id == PLAN_APPROVAL_TOOL and approval.workflow_run_id is not None:
        # A goal run's plan: the decision resumes or ends the run itself
        # (no worker is waiting on this one).
        service = WorkflowService(session)
        run = await service.get_run(approval.workflow_run_id, user.id)
        if run.status == "planned" and (run.config or {}).get("plan_approval_id") == approval.id:
            await service.apply_plan_decision(
                run, decision == ApprovalStatus.approved.value, reason
            )
    elif approval.tool_id == STEP_APPROVAL_TOOL and approval.workflow_run_id is not None:
        # A step checkpoint of a parked run: once every step it waits on is
        # decided, the run is re-queued from its checkpoint.
        service = WorkflowService(session)
        run = await service.get_run(approval.workflow_run_id, user.id)
        await service.apply_step_decision(run, approval.id, decision == ApprovalStatus.approved.value)
    await AuditService(session).record(
        f"approval.{decision}",
        actor_user_id=user.id,
        resource_type="approval",
        resource_id=approval_id,
        details={
            "tool_id": approval.tool_id,
            "execution_id": approval.execution_id,
            "workflow_run_id": approval.workflow_run_id,
        },
        request=request,
    )
    response = _response(approval)
    await session.commit()
    return response


@router.post("/{approval_id}/approve", response_model=ApprovalResponse)
async def approve(
    approval_id: ApprovalIdPath,
    request: Request,
    payload: ApprovalDecisionRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ApprovalResponse:
    return await _decide(
        approval_id, ApprovalStatus.approved.value, payload, request, current_user, session
    )


@router.post("/{approval_id}/reject", response_model=ApprovalResponse)
async def reject(
    approval_id: ApprovalIdPath,
    request: Request,
    payload: ApprovalDecisionRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ApprovalResponse:
    return await _decide(
        approval_id, ApprovalStatus.rejected.value, payload, request, current_user, session
    )

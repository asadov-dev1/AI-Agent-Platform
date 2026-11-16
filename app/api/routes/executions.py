"""Execution history: the durable record of what the agents did for an
assistant message, and its ordered event log.

Read-only. Executions and their events are written only by the chat
service and the workers; there is deliberately no client-facing write
endpoint. For live progress while an execution runs, see
app/api/routes/realtime.py -- both read the same ``execution_events``
rows, so the stream and this API can never disagree.
"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import (
    AfterSequenceQuery,
    BeforeIdQuery,
    ExecutionIdPath,
    POSTGRES_INTEGER_MAX,
)
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.schemas.executions import ExecutionEventResponse, ExecutionResponse
from app.services.execution_history_service import (
    ExecutionHistoryService,
    to_event_response,
    to_execution_response,
)

router = APIRouter(prefix="/api/v1/executions", tags=["executions"])


def _service(session: AsyncSession) -> ExecutionHistoryService:
    return ExecutionHistoryService(
        ExecutionRepository(session),
        ExecutionEventRepository(session),
        ConversationRepository(session),
    )


@router.get("", response_model=list[ExecutionResponse])
async def list_executions(
    conversation_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ExecutionResponse]:
    """The caller's executions, newest first, keyset-paginated: pass the
    `id` of the last item as `before_id` for the next page. With
    `conversation_id`, only that conversation's executions (404 if the
    conversation is not the caller's)."""
    executions = await _service(session).list_executions(
        current_user.id,
        conversation_id=conversation_id,
        before_id=before_id,
        limit=limit,
    )
    return [to_execution_response(e) for e in executions]


@router.get("/{execution_id}", response_model=ExecutionResponse)
async def get_execution(
    execution_id: ExecutionIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ExecutionResponse:
    execution = await _service(session).get_execution(execution_id, current_user.id)
    return to_execution_response(execution)


@router.get("/{execution_id}/events", response_model=list[ExecutionEventResponse])
async def list_execution_events(
    execution_id: ExecutionIdPath,
    after_sequence: AfterSequenceQuery = 0,
    limit: int = Query(default=100, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ExecutionEventResponse]:
    """An execution's events in sequence order. To page, pass the
    `sequence` of the last item as `after_sequence`; a page shorter than
    `limit` is the end of what has been recorded so far."""
    events = await _service(session).list_events(
        execution_id, current_user.id, after_sequence=after_sequence, limit=limit
    )
    return [to_event_response(e) for e in events]


@router.post("/{execution_id}/cancel", response_model=ExecutionResponse)
async def cancel_execution(
    execution_id: ExecutionIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ExecutionResponse:
    """Cancels a pending or running execution the caller owns.

    One transaction moves the execution to ``cancelled``, fails its
    pending assistant message, expires any approval it is waiting on and
    appends an ``execution_cancelled`` event. The worker notices at its
    next heartbeat (or immediately, if it was waiting for an approval)
    and stops; whatever it produces after this point is discarded by the
    message's own status guard. Tokens the provider already consumed for
    a cancelled execution are not recorded as usage.
    """
    from app.core.exceptions import ConflictError
    from app.repositories.approval_repository import ApprovalRepository
    from app.repositories.message_repository import MessageRepository

    service = _service(session)
    await service.get_execution(execution_id, current_user.id)  # 404 if not the caller's
    executions = ExecutionRepository(session)
    if not await executions.cancel_open(execution_id, current_user.id):
        raise ConflictError("This execution has already finished")
    await MessageRepository(session).fail_pending(execution_id, "Cancelled by user")
    await ApprovalRepository(session).expire_for_execution(execution_id)
    await ExecutionEventRepository(session).append(
        execution_id,
        "execution_cancelled",
        {"execution_id": execution_id, "cancelled_by": "user"},
    )
    await session.commit()
    execution = await executions.get_fresh(execution_id)
    return to_execution_response(execution)

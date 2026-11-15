from app.core.event_payload_sanitizer import sanitize_event_payload
from app.core.exceptions import NotFoundError
from app.domain.conversations.models import Execution, ExecutionEvent
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.schemas.executions import ExecutionEventResponse, ExecutionResponse


def to_execution_response(execution: Execution) -> ExecutionResponse:
    return ExecutionResponse(
        id=execution.id,
        message_id=execution.id,
        conversation_id=execution.conversation_id,
        status=execution.status,
        selected_agent_id=execution.selected_agent_id,
        selected_model=execution.selected_model,
        created_at=execution.created_at,
        started_at=execution.started_at,
        completed_at=execution.completed_at,
    )


def to_event_response(event: ExecutionEvent) -> ExecutionEventResponse:
    """The single place an event row becomes client-visible data. The
    payload is sanitized again on the way out: rows written before
    payload sanitization existed are covered too, and a stored payload
    is never trusted just because it is stored."""
    return ExecutionEventResponse(
        execution_id=event.execution_id,
        sequence=event.sequence,
        event_type=event.event_type,
        payload=sanitize_event_payload(event.event_type, event.payload),
        created_at=event.created_at,
    )


class ExecutionHistoryService:
    """Read-only access to a user's execution history and event logs.

    Every method takes the authenticated user's id and can only ever
    return that user's executions: ownership is enforced here AND in the
    repository queries. Something that exists but belongs to another
    user is reported exactly like something that does not exist.
    """

    def __init__(
        self,
        execution_repository: ExecutionRepository,
        execution_event_repository: ExecutionEventRepository,
        conversation_repository: ConversationRepository,
    ):
        self._executions = execution_repository
        self._events = execution_event_repository
        self._conversations = conversation_repository

    async def list_executions(
        self,
        user_id: int,
        *,
        conversation_id: int | None,
        before_id: int | None,
        limit: int,
    ) -> list[Execution]:
        if conversation_id is not None:
            if await self._conversations.get_owned(conversation_id, user_id) is None:
                raise NotFoundError("Conversation not found")
        return await self._executions.list_owned_page(
            user_id, conversation_id=conversation_id, before_id=before_id, limit=limit
        )

    async def get_execution(self, execution_id: int, user_id: int) -> Execution:
        execution = await self._executions.get_owned(execution_id, user_id)
        if execution is None:
            raise NotFoundError("Execution not found")
        return execution

    async def list_events(
        self, execution_id: int, user_id: int, *, after_sequence: int, limit: int
    ) -> list[ExecutionEvent]:
        await self.get_execution(execution_id, user_id)
        return await self._events.list_owned_page(
            execution_id, user_id, after_sequence=after_sequence, limit=limit
        )

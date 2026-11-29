"""Owner-facing view and reconciliation of tool-operation records
(app/tools/idempotency.py).

An ``uncertain`` operation is one the platform cannot prove did or did not
take effect; it is never repeated automatically. Its owner -- who can check
the external system -- settles it here. Only the owner sees or settles a
record (anyone else gets 404), and only ``uncertain`` records can be
settled, as a single compare-and-set.
"""
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.event_payload_sanitizer import sanitize_event_payload
from app.core.exceptions import ConflictError, NotFoundError
from app.domain.tool_operations.models import OperationStatus, ToolOperation
from app.marketplace.secret_box import seal
from app.repositories.tool_operation_repository import ToolOperationRepository
from app.schemas.tool_operations import ToolOperationResponse
from app.tools.idempotency import RESULT_PURPOSE

_CONFIRMED_RESULT = (
    "This action was carried out by an earlier attempt; the user confirmed that it took effect. "
    "It was not repeated."
)


def to_response(operation: ToolOperation) -> ToolOperationResponse:
    return ToolOperationResponse(
        id=operation.id, workflow_run_id=operation.workflow_run_id, execution_id=operation.execution_id,
        step_key=operation.step_key, tool_id=operation.tool_id, status=operation.status,
        side_effect=operation.side_effect, provider_idempotent=operation.provider_idempotent,
        tries=operation.tries, summary=sanitize_event_payload("tool_operation", operation.summary or {}),
        error=operation.error, resolution=operation.resolution, has_result=operation.result_sealed is not None,
        created_at=operation.created_at, started_at=operation.started_at, finished_at=operation.finished_at,
    )


class ToolOperationService:
    def __init__(self, session: AsyncSession):
        self._session = session
        self._repo = ToolOperationRepository(session)

    async def list_page(self, user_id: int, **filters) -> list[ToolOperation]:
        return await self._repo.list_page(user_id, **filters)

    async def resolve(self, operation_id: int, user_id: int, outcome: str) -> ToolOperation:
        if await self._repo.get_owned(operation_id, user_id) is None:
            raise NotFoundError("Operation not found")
        if outcome == "completed":
            settled = await self._repo.settle(
                operation_id, from_statuses=(OperationStatus.uncertain.value,), user_id=user_id,
                status=OperationStatus.completed.value, resolution="user_confirmed_completed",
                result_sealed=seal(get_settings(), {"r": _CONFIRMED_RESULT}, purpose=RESULT_PURPOSE),
            )
        else:
            settled = await self._repo.settle(
                operation_id, from_statuses=(OperationStatus.uncertain.value,), user_id=user_id,
                status=OperationStatus.failed.value, resolution="user_confirmed_not_executed",
                error="The user confirmed that this action did not take effect.",
            )
        if not settled:
            raise ConflictError("Only an operation whose outcome is uncertain can be resolved")
        return await self._repo.get_owned(operation_id, user_id)

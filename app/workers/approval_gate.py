"""Human-in-the-loop gate for one chat execution.

When an agent calls a tool that requires approval, the worker:

1. records a ``tool_approvals`` row (pending, with an expiry) and a
   notification for the execution's owner, and emits an
   ``approval_requested`` progress event -- which is how the UI learns
   there is something to decide;
2. waits, polling the row, until the owner approves or rejects it
   (POST /api/v1/approvals/{id}/approve|reject) or the expiry passes;
3. emits ``approval_resolved`` and tells the executor the outcome.

The wait uses short-lived sessions of its own, so no transaction is held
open while a human thinks. The execution's heartbeat keeps running
during the wait; cancelling the execution cancels the wait with it.
An unanswered request expires and is treated as "not approved".
"""
import asyncio
import time
from datetime import datetime, timedelta, timezone

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.domain.approvals.models import ApprovalStatus
from app.repositories.approval_repository import ApprovalRepository
from app.services.notification_service import NotificationService

logger = get_logger(__name__)


class ExecutionApprovalGate:
    def __init__(self, progress, execution_id: int, user_id: int):
        self._progress = progress
        self._execution_id = execution_id
        self._user_id = user_id

    async def __call__(self, tool, arguments: dict) -> tuple[bool, str]:
        settings = get_settings()
        timeout = settings.approval_timeout_seconds
        async with new_worker_session_context() as session:
            approval = await ApprovalRepository(session).add(
                execution_id=self._execution_id,
                user_id=self._user_id,
                tool_id=tool.id,
                risk_level=tool.risk_level.value,
                arguments=arguments,
                status=ApprovalStatus.pending.value,
                expires_at=datetime.now(timezone.utc) + timedelta(seconds=timeout),
            )
            approval_id = approval.id
            await NotificationService(session).notify(
                self._user_id,
                kind="approval.requested",
                title=f"Approval needed: {tool.id}",
                body="An agent wants to run a tool that needs your approval.",
                resource_type="approval",
                resource_id=approval_id,
            )
            await session.commit()

        await self._progress.emit(
            "approval_requested",
            {
                "approval_id": approval_id,
                "tool_id": tool.id,
                "risk_level": tool.risk_level.value,
                "arguments": arguments,
                "expires_in_seconds": int(timeout),
            },
        )

        deadline = time.monotonic() + timeout
        status, reason = ApprovalStatus.pending.value, None
        while time.monotonic() < deadline:
            await asyncio.sleep(settings.approval_poll_interval_seconds)
            async with new_worker_session_context() as session:
                found = await ApprovalRepository(session).get_status(approval_id)
            if found is None:  # execution (and its approvals) deleted
                status = ApprovalStatus.expired.value
                break
            status, reason = found
            if status != ApprovalStatus.pending.value:
                break
        if status == ApprovalStatus.pending.value:
            async with new_worker_session_context() as session:
                repo = ApprovalRepository(session)
                if await repo.expire(approval_id):
                    status = ApprovalStatus.expired.value
                else:  # decided in the last instant
                    status, reason = await repo.get_status(approval_id) or (
                        ApprovalStatus.expired.value,
                        None,
                    )
                await session.commit()

        await self._progress.emit(
            "approval_resolved",
            {"approval_id": approval_id, "tool_id": tool.id, "status": status},
        )
        logger.info(
            "tool_approval_resolved",
            extra={"approval_id": approval_id, "tool_id": tool.id, "status": status},
        )
        if status == ApprovalStatus.approved.value:
            return True, "approved"
        return False, "rejected" if status == ApprovalStatus.rejected.value else "no answer in time"

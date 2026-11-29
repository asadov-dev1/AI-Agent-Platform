"""Human-in-the-loop gate for one chat execution or one workflow run.

When an agent calls a tool that requires approval, the worker:

1. records a ``tool_approvals`` row (pending, with an expiry) and a
   notification for the execution's owner, and emits an
   ``approval_requested`` progress event -- which is how the UI learns
   there is something to decide;
2. waits, polling the row, until the owner approves or rejects it
   (POST /api/v1/approvals/{id}/approve|reject) or the expiry passes;
3. emits ``approval_resolved`` and tells the executor the outcome -- unless
   the execution was cancelled or re-queued meanwhile: the chat gate then
   stops the attempt (ExecutionLeaseLost) without emitting anything.

The wait uses short-lived sessions of its own, so no transaction is held
open while a human thinks. The execution's heartbeat keeps running
during the wait; cancelling the execution cancels the wait with it.
An unanswered request expires and is treated as "not approved".

Workflow runs are unattended: ``WorkflowApprovalGate`` applies the same
protocol with no live stream -- the owner learns of the request from the
notification (and the approvals list) -- and adds a per-run cap on
requests. Every non-approval (rejected, expired, over the cap, approvals
disabled) is a denial the agent sees and continues from; nothing an
absent human did not explicitly approve ever runs.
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


class _ApprovalGate:
    def __init__(
        self,
        progress,
        user_id: int,
        *,
        execution_id: int | None = None,
        workflow_run_id: int | None = None,
        context: str = "",
    ):
        self._progress = progress  # None: no live stream (workflow runs)
        self._execution_id = execution_id
        self._workflow_run_id = workflow_run_id
        self._user_id = user_id
        self._context = context

    async def _assert_owned(self) -> None:
        """No-op by default; see ExecutionApprovalGate."""

    async def _emit(self, event_type: str, payload: dict) -> None:
        if self._progress is not None:
            await self._progress.emit(event_type, payload)

    async def __call__(self, tool, arguments: dict) -> tuple[bool, str]:
        settings = get_settings()
        timeout = settings.approval_timeout_seconds
        async with new_worker_session_context() as session:
            approval = await ApprovalRepository(session).add(
                execution_id=self._execution_id,
                workflow_run_id=self._workflow_run_id,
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
                body=(
                    f"{self._context}: an agent wants to run a tool that needs your approval."
                    if self._context
                    else "An agent wants to run a tool that needs your approval."
                ),
                resource_type="approval",
                resource_id=approval_id,
            )
            await session.commit()

        await self._emit(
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

        # The cancel endpoint expires a pending approval, so a cancelled
        # execution reaches this point looking like "no answer". Stop the
        # attempt here instead: no event after ``execution_cancelled`` and
        # no further model round for a run the user stopped.
        await self._assert_owned()
        await self._emit(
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


class ExecutionApprovalGate(_ApprovalGate):
    def __init__(self, progress, execution_id: int, user_id: int, recovery_count: int | None = None):
        super().__init__(progress, user_id, execution_id=execution_id)
        # The claim's fencing token (as in ToolCallRecorder): when set, the
        # end of the wait raises ExecutionLeaseLost unless this attempt
        # still owns a running execution.
        self._recovery_count = recovery_count

    async def _assert_owned(self) -> None:
        if self._recovery_count is not None and self._progress is not None:
            await self._progress.assert_owned(self._recovery_count)


class WorkflowApprovalGate(_ApprovalGate):
    """Gate for the steps of one workflow run (see module docstring)."""

    def __init__(self, run_id: int, user_id: int, context: str):
        super().__init__(None, user_id, workflow_run_id=run_id, context=context)
        self._run_id = run_id

    async def __call__(self, tool, arguments: dict) -> tuple[bool, str]:
        settings = get_settings()
        if settings.workflow_approval_mode != "ask":
            return False, "approvals are disabled for workflows"
        async with new_worker_session_context() as session:
            requested = await ApprovalRepository(session).count_for_workflow_run(self._run_id)
        if requested >= settings.workflow_max_approvals_per_run:
            logger.warning(
                "workflow_approval_cap_reached",
                extra={"run_id": self._run_id, "tool_id": tool.id},
            )
            return False, "too many approval requests in this run"
        return await super().__call__(tool, arguments)

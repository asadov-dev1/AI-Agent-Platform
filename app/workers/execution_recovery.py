"""Execution lease (heartbeat) and stale-execution recovery.

A chat execution is owned by exactly one worker at a time. Ownership is
the ``executions`` row itself: ``status='running'`` plus a lease clock
(``heartbeat_at``) the owning worker refreshes while it works. A worker
that dies hard (OOM kill, host loss, ``kill -9``) can run none of its
own failure handling, so its execution would stay 'running' -- and its
message 'pending' -- forever. This module is the recovery path:

* ``execution_heartbeat``  -- held by the worker around one attempt;
  refreshes the lease and stops the attempt if the lease was lost.
* ``recover_stale_executions`` -- the reaper, run periodically by Celery
  Beat (``app.workers.tasks.recover_stale_executions``).
* ``fail_execution_terminal`` -- the single terminal-failure transition
  (message + execution + event + metric), shared with the worker.

It adds no second state machine: every transition goes through the same
guarded repository methods the worker uses, so whichever of
worker/reaper commits first wins and the other becomes a no-op.

Durability: all recovery state lives in PostgreSQL. A re-queue is a
transactional outbox reset, published by the existing outbox poller;
nothing here depends on Redis contents surviving.
"""
import asyncio
import contextlib
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import AsyncIterator

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.domain.conversations.models import MessageStatus
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_metrics_repository import ExecutionMetricsRepository
from app.repositories.execution_repository import (
    HEARTBEAT_LOST,
    ExecutionRepository,
    StaleExecution,
)
from app.repositories.message_repository import MessageRepository
from app.repositories.outbox_repository import OutboxRepository

logger = get_logger(__name__)

# User-facing wording only; the operational detail is in the event
# payload's error_type and in the logs.
ABANDONED_ERROR = "The execution was interrupted and could not be recovered."
ABANDONED_ERROR_TYPE = "ExecutionAbandoned"

OUTCOME_REQUEUED = "requeued"
OUTCOME_FAILED = "failed"
OUTCOME_RECONCILED = "reconciled"
OUTCOME_AWAITING_DISPATCH = "awaiting_dispatch"
OUTCOME_SKIPPED = "skipped"


class ExecutionLeaseLost(Exception):
    """The reaper re-queued this execution while the worker was still
    (slowly) working on it. Another attempt owns it now; this one must
    stop without touching message or execution state."""


async def fail_execution_terminal(
    session,
    message_id: int,
    error: str,
    *,
    error_type: str,
    retry_count: int = 0,
    latency_ms: int = 0,
    extra_payload: dict | None = None,
) -> bool:
    """Moves ALL execution state to terminal failure in the caller's
    transaction: the message, the execution row, an execution_failed
    event and the execution metric. Does not commit.

    Idempotent: the message's guarded pending -> failed transition is
    the arbiter. Returns False, writing nothing, when the message was
    already completed/failed by another path.
    """
    messages = MessageRepository(session)
    message = await messages.get_by_id(message_id)
    if not await messages.fail_pending(message_id, error):
        return False

    failed_at = datetime.now(timezone.utc)
    if await ExecutionRepository(session).fail_execution(message_id, failed_at):
        await ExecutionEventRepository(session).append(
            message_id,
            "execution_failed",
            {
                "execution_id": message_id,
                "error_type": error_type,
                "error_message": error,
                "retry_count": retry_count,
                "failed_at": failed_at.isoformat(),
                **(extra_payload or {}),
            },
        )
    if message is not None:
        await ExecutionMetricsRepository(session).record(
            message_id=message_id,
            status="failed",
            latency_ms=latency_ms,
            retry_count=retry_count,
            model=message.selected_model,
            agent_id=message.selected_agent_id,
        )
    return True


@asynccontextmanager
async def execution_heartbeat(execution_id: int, recovery_count: int) -> AsyncIterator[None]:
    """Keeps the lease of a claimed execution alive for the duration of
    the ``async with`` body.

    A background task on the caller's event loop refreshes
    ``heartbeat_at`` every ``execution_heartbeat_interval_seconds``
    through its OWN short-lived session (the attempt's session is busy
    and AsyncSession is not safe for concurrent use). It runs on the
    same loop as the attempt on purpose: if that loop is dead or
    blocked, the heartbeat stops too, which is exactly the signal the
    reaper needs.

    If a heartbeat finds the lease lost, the attempt is cancelled at its
    current await and the body raises ExecutionLeaseLost. A heartbeat
    that merely fails (database blip) is logged and retried; nothing is
    cancelled on a transient error.
    """
    interval = get_settings().execution_heartbeat_interval_seconds
    owner = asyncio.current_task()
    lease = {"lost": False}

    async def _beat() -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                async with new_worker_session_context() as session:
                    state = await ExecutionRepository(session).heartbeat(
                        execution_id, recovery_count
                    )
                    await session.commit()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning(
                    "execution_heartbeat_failed",
                    exc_info=True,
                    extra={"execution_id": execution_id},
                )
                continue
            if state == HEARTBEAT_LOST:
                lease["lost"] = True
                if owner is not None:
                    owner.cancel()
                return

    beat = asyncio.create_task(_beat())
    try:
        yield
    except asyncio.CancelledError:
        if lease["lost"]:
            if owner is not None:
                owner.uncancel()
            raise ExecutionLeaseLost(
                f"execution {execution_id} was re-queued by stale-execution recovery"
            ) from None
        raise
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat


@dataclass
class RecoveryReport:
    examined: int = 0
    requeued: int = 0
    failed: int = 0
    reconciled: int = 0
    awaiting_dispatch: int = 0
    skipped: int = 0
    errors: int = 0

    def count(self, outcome: str) -> None:
        setattr(self, outcome, getattr(self, outcome) + 1)

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


async def _reconcile_with_terminal_message(session, stale: StaleExecution, message) -> str:
    """The message already reached a terminal state but its execution row
    was left open (a crash between the two writes, or data written by an
    older release). The message is what the user saw, so the execution
    is closed to agree with it. No reply, usage or metric is invented."""
    execution = stale.execution
    now = datetime.now(timezone.utc)
    executions = ExecutionRepository(session)
    events = ExecutionEventRepository(session)

    if message.status == MessageStatus.completed.value:
        if not await executions.complete_open(execution.id, now):
            return OUTCOME_SKIPPED
        await events.append(
            execution.id,
            "execution_completed",
            {
                "execution_id": execution.id,
                "completed_at": now.isoformat(),
                "agent_id": execution.selected_agent_id,
                "model": execution.selected_model,
                "final_status": "completed",
                "reconciled": True,
            },
        )
        return OUTCOME_RECONCILED

    if not await executions.fail_execution(execution.id, now):
        return OUTCOME_SKIPPED
    await events.append(
        execution.id,
        "execution_failed",
        {
            "execution_id": execution.id,
            "error_type": ABANDONED_ERROR_TYPE,
            "error_message": message.error or ABANDONED_ERROR,
            "retry_count": execution.recovery_count,
            "failed_at": now.isoformat(),
            "reconciled": True,
        },
    )
    # ON CONFLICT DO NOTHING: an existing metric for this message is kept.
    await ExecutionMetricsRepository(session).record(
        message_id=execution.id,
        status="failed",
        latency_ms=stale.observed_runtime_ms,
        retry_count=execution.recovery_count,
        model=message.selected_model,
        agent_id=message.selected_agent_id,
    )
    return OUTCOME_RECONCILED


async def _recover_one(session, stale: StaleExecution, settings: Settings) -> tuple[str, str]:
    """Decides and applies the recovery of one locked stale execution.
    Returns (outcome, reason). The caller commits."""
    execution = stale.execution
    message = await MessageRepository(session).get_fresh(execution.id)
    if message is None:  # impossible while the FK holds; never guess
        return OUTCOME_SKIPPED, "message_missing"

    if message.status != MessageStatus.pending.value:
        outcome = await _reconcile_with_terminal_message(session, stale, message)
        return outcome, f"message_already_{message.status}"

    async def fail(reason: str) -> tuple[str, str]:
        failed = await fail_execution_terminal(
            session,
            execution.id,
            ABANDONED_ERROR,
            error_type=ABANDONED_ERROR_TYPE,
            retry_count=execution.recovery_count,
            latency_ms=stale.observed_runtime_ms,
            extra_payload={"reason": reason, "stale_status": execution.status},
        )
        return (OUTCOME_FAILED if failed else OUTCOME_SKIPPED), reason

    # Same budget as the worker's own provider retries: a crash consumes
    # an attempt exactly like a retryable provider failure does.
    if execution.recovery_count >= settings.celery_task_max_retries:
        return await fail("recovery_attempts_exhausted")
    # A reply this late is worse than an honest failure, and after a long
    # outage it stops the reaper from replaying a backlog at the provider.
    if stale.age_seconds > settings.execution_recovery_max_age_seconds:
        return await fail("too_old_to_retry")

    was_running = execution.status == "running"
    queued = await OutboxRepository(session).requeue_for_message(execution.id)
    if queued == "missing":
        return await fail("no_dispatchable_outbox_row")
    if queued == "already_queued" and not was_running:
        # Still waiting for the outbox poller (broker or Beat outage).
        # That is the poller's job; counting it against the execution
        # would fail work that was never attempted.
        return OUTCOME_AWAITING_DISPATCH, "outbox_not_yet_published"

    if not await ExecutionRepository(session).requeue_for_recovery(execution.id):
        return OUTCOME_SKIPPED, "no_longer_open"
    return OUTCOME_REQUEUED, "worker_lost" if was_running else "task_lost"


async def recover_stale_executions(limit: int | None = None) -> RecoveryReport:
    """One bounded reaper pass. Safe to run concurrently and repeatedly.

    Each stale execution is handled in its own transaction under a row
    lock (SKIP LOCKED), so concurrent passes never process the same
    execution, a pass that dies mid-way leaves no partial state, and one
    failing row cannot block the rest. A second pass over already
    recovered executions finds nothing: they are no longer stale.
    """
    settings = get_settings()
    batch = limit if limit is not None else settings.execution_recovery_batch_size
    report = RecoveryReport()
    last_id = 0

    async with new_worker_session_context() as session:
        executions = ExecutionRepository(session)
        for _ in range(max(batch, 0)):
            try:
                stale = await executions.lock_next_stale(
                    after_id=last_id,
                    running_stale_seconds=settings.execution_stale_after_seconds,
                    pending_stale_seconds=settings.execution_pending_stale_after_seconds,
                )
                if stale is None:
                    await session.rollback()
                    break
                last_id = stale.execution.id
                snapshot = {
                    "execution_id": stale.execution.id,
                    "stale_status": stale.execution.status,
                    "recovery_count": stale.execution.recovery_count,
                    "age_seconds": int(stale.age_seconds),
                }
                outcome, reason = await _recover_one(session, stale, settings)
                await session.commit()
            except Exception:
                await session.rollback()
                report.errors += 1
                logger.error(
                    "execution_recovery_error",
                    exc_info=True,
                    extra={"after_execution_id": last_id},
                )
                if last_id == 0:
                    break  # the scan itself failed; nothing to step past
                continue

            report.examined += 1
            report.count(outcome)
            logger.warning(
                "execution_recovered",
                extra={**snapshot, "outcome": outcome, "reason": reason},
            )

    if report.examined or report.errors:
        logger.info("execution_recovery_pass", extra=report.as_dict())
    return report

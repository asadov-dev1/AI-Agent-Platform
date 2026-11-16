"""Stale-execution recovery: the lease/heartbeat a worker holds on a
running execution and the reaper that finishes what a dead worker could
not (app/workers/execution_recovery.py).

A "crashed worker" is reproduced exactly as PostgreSQL sees one: an
execution left 'running' whose heartbeat stopped. Everything runs against
the real database through the same sessions production code opens.
"""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import func, select, text

from app.clients.llm.base import LLMUsage
from app.core.config import get_settings
from app.domain.conversations.execution_metric_model import ExecutionMetric
from app.domain.conversations.models import MessageRole, MessageStatus, Outbox
from app.domain.usages.models import UsageRecord
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import (
    HEARTBEAT_ALIVE,
    HEARTBEAT_FINISHED,
    HEARTBEAT_LOST,
    ExecutionRepository,
)
from app.repositories.message_repository import MessageRepository
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.user_repository import UserRepository
from app.workers import execution_recovery as recovery
from app.workers import tasks as tasks_module
from app.workers.celery_app import celery_app

pytestmark = pytest.mark.asyncio

MAX_RETRIES = get_settings().celery_task_max_retries


async def _execution(
    session,
    username: str,
    *,
    status: str = "running",
    silent_for: float | None = 600.0,
    age: float = 60.0,
    recovery_count: int = 0,
    outbox: str | None = "delivered",
    message_status: str = MessageStatus.pending.value,
) -> int:
    """An execution as ChatService + the outbox poller leave it, then
    moved to ``status`` with its last sign of life ``silent_for`` seconds
    ago and created ``age`` seconds ago (database clock)."""
    user = await UserRepository(session).create(username, "hash")
    conversation = await ConversationRepository(session).create(user.id)
    messages = MessageRepository(session)
    await messages.add(
        conversation.id, MessageRole.user.value, "hi", MessageStatus.completed.value
    )
    pending = await messages.add(
        conversation.id,
        MessageRole.assistant.value,
        "",
        MessageStatus.pending.value,
        selected_agent_id="general_agent",
        selected_model="deepseek/deepseek-chat",
    )
    await ExecutionRepository(session).create(
        execution_id=pending.id,
        conversation_id=conversation.id,
        user_id=user.id,
        status="pending",
    )
    await ExecutionEventRepository(session).add(
        execution_id=pending.id,
        sequence=1,
        event_type="execution_queued",
        payload={"execution_id": pending.id},
    )
    if outbox is not None:
        row = await OutboxRepository(session).add(
            task_type="chat",
            payload={"message_id": pending.id, "request_id": "req-1"},
            message_id=pending.id,
        )
        row.status = outbox
    await session.flush()

    silent_sql = (
        "now() - make_interval(secs => CAST(:silent AS double precision))"
        if silent_for is not None
        else "NULL"
    )
    started_sql = "created_at" if status == "running" else "NULL"
    await session.execute(
        text(
            "UPDATE executions SET status = :status, recovery_count = :rc, "
            "created_at = now() - make_interval(secs => CAST(:age AS double precision)), "
            f"heartbeat_at = {silent_sql} WHERE id = :id"
        ),
        {
            "status": status,
            "rc": recovery_count,
            "age": max(age, silent_for or 0.0),
            "id": pending.id,
            **({"silent": silent_for} if silent_for is not None else {}),
        },
    )
    await session.execute(
        text(f"UPDATE executions SET started_at = {started_sql} WHERE id = :id"),
        {"id": pending.id},
    )
    if status == "running":
        await ExecutionEventRepository(session).add(
            execution_id=pending.id,
            sequence=2,
            event_type="execution_started",
            payload={"execution_id": pending.id},
        )
    if message_status != MessageStatus.pending.value:
        await session.execute(
            text("UPDATE messages SET status = :s, error = :e WHERE id = :id"),
            {
                "s": message_status,
                "e": "earlier failure" if message_status == "failed" else None,
                "id": pending.id,
            },
        )
    await session.commit()
    return pending.id


async def _state(session, message_id: int):
    message = await MessageRepository(session).get_fresh(message_id)
    execution = await ExecutionRepository(session).get_fresh(message_id)
    events = await ExecutionEventRepository(session).get_all_events(message_id)
    return message, execution, events


async def _outbox_status(session, message_id: int) -> str | None:
    row = await OutboxRepository(session).get_by_message_id(message_id)
    if row is None:
        return None
    await session.refresh(row)
    return row.status


async def _count(session, model, column, message_id: int) -> int:
    return (
        await session.execute(
            select(func.count()).select_from(model).where(column == message_id)
        )
    ).scalar_one()


def _recovery_settings(monkeypatch, **overrides) -> None:
    settings = get_settings().model_copy(update=overrides)
    monkeypatch.setattr(recovery, "get_settings", lambda: settings)


# --------------------------------------------------------------------------
# Worker crash -> re-queue -> a new attempt finishes the work exactly once
# --------------------------------------------------------------------------


async def test_crashed_worker_execution_is_requeued_and_completes_exactly_once(
    independent_session, approving_reviewer
):
    message_id = await _execution(independent_session, "crash_user")

    report = await recovery.recover_stale_executions()

    assert report.as_dict() == {
        "examined": 1, "requeued": 1, "failed": 0, "reconciled": 0,
        "awaiting_dispatch": 0, "skipped": 0, "errors": 0,
    }
    message, execution, events = await _state(independent_session, message_id)
    assert message.status == MessageStatus.pending.value  # nothing user-visible yet
    assert execution.status == "pending"
    assert execution.started_at is None
    assert execution.recovery_count == 1
    assert [e.event_type for e in events] == ["execution_queued", "execution_started"]
    # The durable hand-off: the existing outbox poller will publish it again.
    assert await _outbox_status(independent_session, message_id) == "pending"

    usage = LLMUsage(input_tokens=1000, output_tokens=500, total_tokens=1500)
    with patch.object(
        tasks_module.BaseAgent,
        "respond_with_tools",
        new=AsyncMock(return_value=("recovered answer", usage)),
    ):
        await tasks_module._process_chat_message_async(message_id)
        # A duplicate delivery of the same task (broker redelivery racing
        # the outbox re-publish) must be a no-op.
        await tasks_module._process_chat_message_async(message_id)

    message, execution, events = await _state(independent_session, message_id)
    assert message.status == MessageStatus.completed.value
    assert message.content == "recovered answer"
    assert execution.status == "completed"
    types = [e.event_type for e in events]
    assert types == [
        "execution_queued",
        "execution_started",  # the crashed attempt
        "execution_started",  # the recovered attempt, NOT dropped
        "message_update",
        "execution_completed",
    ]
    sequences = [e.sequence for e in events]
    assert sequences == sorted(set(sequences))
    assert await _count(independent_session, UsageRecord, UsageRecord.message_id, message_id) == 1
    assert (
        await _count(independent_session, ExecutionMetric, ExecutionMetric.message_id, message_id)
        == 1
    )


async def test_recovered_attempt_events_are_not_dropped_after_earlier_tool_events(
    independent_session, approving_reviewer
):
    """Regression: sequences were fixed per attempt, so a second attempt
    reused the numbers of the first one's tool events and add_idempotent
    silently dropped its message_update."""
    message_id = await _execution(independent_session, "tool_events_user")
    await ExecutionEventRepository(independent_session).add(
        execution_id=message_id, sequence=4, event_type="tool_completed",
        payload={"execution_id": message_id},
    )
    await independent_session.commit()
    await recovery.recover_stale_executions()

    with patch.object(
        tasks_module.BaseAgent,
        "respond_with_tools",
        new=AsyncMock(return_value=("answer", LLMUsage())),
    ):
        await tasks_module._process_chat_message_async(message_id)

    _, _, events = await _state(independent_session, message_id)
    assert [e.event_type for e in events][-3:] == [
        "execution_started", "message_update", "execution_completed",
    ]
    assert events[-3].sequence > 4


# --------------------------------------------------------------------------
# Genuinely active executions are never touched
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status, silent_for, age",
    [
        ("running", 5.0, 5.0),        # just claimed
        ("running", 5.0, 3000.0),     # long-running, but heartbeating
        ("pending", None, 30.0),      # queued, not picked up yet
        ("pending", 30.0, 3000.0),    # waiting out a retry backoff
    ],
)
async def test_active_executions_are_not_recovered(
    independent_session, status, silent_for, age
):
    message_id = await _execution(
        independent_session, "active_user", status=status, silent_for=silent_for, age=age
    )

    report = await recovery.recover_stale_executions()

    assert report.examined == 0
    message, execution, events = await _state(independent_session, message_id)
    assert message.status == MessageStatus.pending.value
    assert execution.status == status
    assert execution.recovery_count == 0
    assert await _outbox_status(independent_session, message_id) == "delivered"


async def test_terminal_executions_are_never_scanned(independent_session):
    message_id = await _execution(independent_session, "terminal_user")
    await independent_session.execute(
        text("UPDATE executions SET status = 'completed' WHERE id = :id"), {"id": message_id}
    )
    await independent_session.execute(
        text("UPDATE messages SET status = 'completed', content = 'done' WHERE id = :id"),
        {"id": message_id},
    )
    await independent_session.commit()

    assert (await recovery.recover_stale_executions()).examined == 0
    message, execution, _ = await _state(independent_session, message_id)
    assert (message.status, message.content, execution.status) == (
        "completed", "done", "completed",
    )


async def test_worker_heartbeat_keeps_a_long_running_execution_alive(
    independent_session, monkeypatch
):
    """The lease is about to expire; the worker's heartbeat renews it,
    so the reaper leaves the execution alone."""
    message_id = await _execution(independent_session, "heartbeat_user", silent_for=119.0)
    _recovery_settings(monkeypatch, execution_heartbeat_interval_seconds=0.05)

    async with recovery.execution_heartbeat(message_id, recovery_count=0):
        await asyncio.sleep(1.5)  # > 1s: the lease is now past 120s unless renewed
        report = await recovery.recover_stale_executions()

    assert report.examined == 0
    _, execution, _ = await _state(independent_session, message_id)
    assert execution.status == "running"
    assert execution.recovery_count == 0


async def test_heartbeat_reports_alive_lost_and_finished(independent_session):
    message_id = await _execution(independent_session, "hb_states_user", silent_for=5.0)
    executions = ExecutionRepository(independent_session)

    assert await executions.heartbeat(message_id, 0) == HEARTBEAT_ALIVE
    # The same claim finishing its own work is not a lost lease.
    await executions.fail_execution(message_id, None)
    assert await executions.heartbeat(message_id, 0) == HEARTBEAT_FINISHED
    # A different fencing token, or no row at all, is.
    assert await executions.heartbeat(message_id, 7) == HEARTBEAT_LOST
    assert await executions.heartbeat(999_999, 0) == HEARTBEAT_LOST
    await independent_session.rollback()


# --------------------------------------------------------------------------
# Lease fencing: a stalled worker that comes back must not interfere
# --------------------------------------------------------------------------


async def test_stalled_worker_stops_when_its_execution_was_requeued(
    independent_session, approving_reviewer, monkeypatch
):
    message_id = await _execution(
        independent_session, "zombie_user", status="pending", silent_for=None, age=1.0
    )
    # The interval must be long enough that the worker reaches the agent
    # call AND the reaper below runs before the first heartbeat: a beat
    # landing between "backdate heartbeat_at" and the reaper's scan would
    # refresh the lease and the reaper would (correctly) find nothing
    # stale. 50 ms used to be enough only because the worker did almost
    # no work before calling the agent.
    _recovery_settings(monkeypatch, execution_heartbeat_interval_seconds=0.5)
    observed = {"cancelled": False}
    working = asyncio.Event()

    async def stalls(self, *args, **kwargs):
        working.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            observed["cancelled"] = True
            raise

    async def reaper_takes_it_over():
        await working.wait()
        await independent_session.execute(
            text("UPDATE executions SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
            {"id": message_id},
        )
        await independent_session.commit()
        return await recovery.recover_stale_executions()

    with patch.object(tasks_module.BaseAgent, "respond_with_tools", new=stalls):
        worker = asyncio.create_task(tasks_module._process_chat_message_bounded(message_id))
        report = await reaper_takes_it_over()
        with pytest.raises(recovery.ExecutionLeaseLost):
            await asyncio.wait_for(worker, timeout=10)

    assert report.requeued == 1
    assert observed["cancelled"] is True  # the in-flight provider call was stopped
    message, execution, events = await _state(independent_session, message_id)
    # The stalled worker wrote nothing: the re-queued attempt owns it.
    assert message.status == MessageStatus.pending.value
    assert execution.status == "pending"
    assert execution.recovery_count == 1
    assert "execution_failed" not in [e.event_type for e in events]


async def test_task_does_not_fail_a_message_whose_lease_it_lost(independent_session):
    """process_chat_message must not run its generic 'unexpected error ->
    mark failed' path for a lost lease: that would fail the message the
    new attempt is processing."""
    message_id = await _execution(
        independent_session, "lease_lost_task_user", status="pending", silent_for=None, age=1.0
    )
    task = tasks_module.process_chat_message

    async def lease_lost(message_id, retry_count=0):
        raise recovery.ExecutionLeaseLost("re-queued")

    def run():
        task.push_request(retries=0)
        try:
            task.run(message_id)
        finally:
            task.pop_request()

    with patch.object(tasks_module, "_process_chat_message_bounded", new=lease_lost):
        with patch.object(tasks_module, "_mark_failed") as mark_failed:
            await asyncio.to_thread(run)
            mark_failed.assert_not_called()

    message, execution, _ = await _state(independent_session, message_id)
    assert message.status == MessageStatus.pending.value
    assert execution.status == "pending"


async def test_stale_claim_cannot_release_a_newer_claim(independent_session):
    """Worker A stalls, the reaper re-queues, worker B claims. A's late
    'release my claim for a retry' must not hand B's execution back."""
    message_id = await _execution(independent_session, "fence_user")
    await recovery.recover_stale_executions()

    executions = ExecutionRepository(independent_session)
    assert await executions.claim_running(message_id, None) is True  # worker B
    await independent_session.commit()

    assert await executions.release_claim(message_id, recovery_count=0) is False  # worker A
    await independent_session.commit()
    _, execution, _ = await _state(independent_session, message_id)
    assert execution.status == "running"

    assert await executions.release_claim(message_id, recovery_count=1) is True  # worker B
    await independent_session.commit()


# --------------------------------------------------------------------------
# Retry exhaustion and terminal failure
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"recovery_count": MAX_RETRIES}, "recovery_attempts_exhausted"),
        ({"age": 7200.0}, "too_old_to_retry"),
        ({"outbox": None}, "no_dispatchable_outbox_row"),
    ],
)
async def test_unrecoverable_execution_fails_terminally_everywhere(
    independent_session, kwargs, reason
):
    message_id = await _execution(independent_session, "exhausted_user", **kwargs)

    report = await recovery.recover_stale_executions()

    assert (report.examined, report.failed, report.requeued) == (1, 1, 0)
    message, execution, events = await _state(independent_session, message_id)
    assert message.status == MessageStatus.failed.value
    assert message.error == recovery.ABANDONED_ERROR
    assert message.content == ""  # no reply is invented
    assert execution.status == "failed"
    assert execution.completed_at is not None
    assert events[-1].event_type == "execution_failed"
    assert events[-1].payload["error_type"] == "ExecutionAbandoned"
    assert events[-1].payload["reason"] == reason
    assert events[-1].payload["retry_count"] == kwargs.get("recovery_count", 0)
    assert events[-1].sequence == events[-2].sequence + 1

    metric = (
        await independent_session.execute(
            select(ExecutionMetric).where(ExecutionMetric.message_id == message_id)
        )
    ).scalar_one()
    assert metric.status == "failed"
    # No usage is fabricated for work that never completed.
    assert await _count(independent_session, UsageRecord, UsageRecord.message_id, message_id) == 0
    # A failed execution is not re-published.
    assert await _outbox_status(independent_session, message_id) in (None, "delivered")


async def test_repeated_crashes_spend_the_budget_then_fail(independent_session):
    """Crash, recover, crash again ... the execution is retried exactly
    celery_task_max_retries times and then fails; it never loops forever."""
    message_id = await _execution(independent_session, "crash_loop_user")

    for attempt in range(1, MAX_RETRIES + 1):
        report = await recovery.recover_stale_executions()
        assert report.requeued == 1, f"recovery {attempt}"
        # The poller publishes it, a worker claims it, and dies again.
        await independent_session.execute(
            text(
                "UPDATE executions SET status = 'running', started_at = now(), "
                "heartbeat_at = now() - interval '1 hour' WHERE id = :id"
            ),
            {"id": message_id},
        )
        await independent_session.execute(
            text("UPDATE outbox SET status = 'delivered' WHERE message_id = :id"),
            {"id": message_id},
        )
        await independent_session.commit()

    report = await recovery.recover_stale_executions()

    assert (report.requeued, report.failed) == (0, 1)
    message, execution, events = await _state(independent_session, message_id)
    assert message.status == MessageStatus.failed.value
    assert execution.status == "failed"
    assert execution.recovery_count == MAX_RETRIES
    assert events[-1].payload["reason"] == "recovery_attempts_exhausted"


# --------------------------------------------------------------------------
# Lost task (never claimed) and outbox interaction
# --------------------------------------------------------------------------


async def test_published_task_that_no_worker_claimed_is_republished(independent_session):
    message_id = await _execution(
        independent_session, "lost_task_user", status="pending", silent_for=None, age=900.0
    )

    report = await recovery.recover_stale_executions()

    assert report.requeued == 1
    _, execution, _ = await _state(independent_session, message_id)
    assert execution.status == "pending"
    assert execution.recovery_count == 1
    assert await _outbox_status(independent_session, message_id) == "pending"
    # Its staleness clock restarted: the next pass leaves it alone.
    assert (await recovery.recover_stale_executions()).examined == 0


async def test_execution_still_waiting_for_the_outbox_poller_is_not_penalised(
    independent_session,
):
    """Broker/Beat outage: the row was never published. That is not a
    failed attempt and must not consume the recovery budget."""
    message_id = await _execution(
        independent_session, "undispatched_user",
        status="pending", silent_for=None, age=900.0, outbox="pending",
    )

    report = await recovery.recover_stale_executions()

    assert (report.examined, report.awaiting_dispatch, report.requeued) == (1, 1, 0)
    message, execution, _ = await _state(independent_session, message_id)
    assert message.status == MessageStatus.pending.value
    assert execution.recovery_count == 0
    assert await _outbox_status(independent_session, message_id) == "pending"


# --------------------------------------------------------------------------
# Reconciliation of rows whose message is already terminal
# --------------------------------------------------------------------------


async def test_running_execution_of_an_already_failed_message_is_closed_as_failed(
    independent_session,
):
    message_id = await _execution(
        independent_session, "reconcile_failed_user", message_status="failed"
    )
    await independent_session.execute(
        text(
            "INSERT INTO execution_metrics (message_id, status, latency_ms, retry_count) "
            "VALUES (:id, 'failed', 156567, 0)"
        ),
        {"id": message_id},
    )
    await independent_session.commit()

    report = await recovery.recover_stale_executions()

    assert (report.examined, report.reconciled) == (1, 1)
    message, execution, events = await _state(independent_session, message_id)
    assert message.status == MessageStatus.failed.value
    assert message.error == "earlier failure"  # the user-visible error is preserved
    assert execution.status == "failed"
    assert events[-1].event_type == "execution_failed"
    assert events[-1].payload["reconciled"] is True
    assert events[-1].payload["error_message"] == "earlier failure"
    metric = (
        await independent_session.execute(
            select(ExecutionMetric).where(ExecutionMetric.message_id == message_id)
        )
    ).scalar_one()
    assert metric.latency_ms == 156567  # the original metric is kept, not replaced
    assert await _outbox_status(independent_session, message_id) == "delivered"


async def test_running_execution_of_an_already_completed_message_is_closed_as_completed(
    independent_session,
):
    message_id = await _execution(
        independent_session, "reconcile_completed_user", message_status="completed"
    )

    report = await recovery.recover_stale_executions()

    assert report.reconciled == 1
    message, execution, events = await _state(independent_session, message_id)
    assert message.status == MessageStatus.completed.value
    assert execution.status == "completed"
    assert events[-1].event_type == "execution_completed"
    assert events[-1].payload["reconciled"] is True
    assert await _count(independent_session, UsageRecord, UsageRecord.message_id, message_id) == 0


# --------------------------------------------------------------------------
# Idempotency, concurrency, bounds
# --------------------------------------------------------------------------


async def test_repeated_reaper_runs_change_nothing_further(independent_session):
    requeued = await _execution(independent_session, "repeat_requeue_user")
    failed = await _execution(
        independent_session, "repeat_failed_user", recovery_count=MAX_RETRIES
    )

    first = await recovery.recover_stale_executions()
    assert (first.requeued, first.failed) == (1, 1)
    before = [await _state(independent_session, mid) for mid in (requeued, failed)]

    for _ in range(3):
        again = await recovery.recover_stale_executions()
        assert again.as_dict() == recovery.RecoveryReport().as_dict()

    after = [await _state(independent_session, mid) for mid in (requeued, failed)]
    for (m0, e0, ev0), (m1, e1, ev1) in zip(before, after):
        assert (m0.status, m0.error) == (m1.status, m1.error)
        assert (e0.status, e0.recovery_count) == (e1.status, e1.recovery_count)
        assert [e.sequence for e in ev0] == [e.sequence for e in ev1]
    assert await _count(independent_session, ExecutionMetric, ExecutionMetric.message_id, failed) == 1


async def test_concurrent_reapers_recover_each_execution_exactly_once(independent_session):
    ids = [
        await _execution(independent_session, f"concurrent_user_{i}") for i in range(6)
    ]
    doomed = await _execution(
        independent_session, "concurrent_doomed_user", recovery_count=MAX_RETRIES
    )

    reports = await asyncio.gather(*(recovery.recover_stale_executions() for _ in range(5)))

    assert sum(r.errors for r in reports) == 0
    assert sum(r.requeued for r in reports) == len(ids)
    assert sum(r.failed for r in reports) == 1
    for message_id in ids:
        _, execution, _ = await _state(independent_session, message_id)
        assert execution.status == "pending"
        assert execution.recovery_count == 1  # never double-counted
    _, _, events = await _state(independent_session, doomed)
    assert [e.event_type for e in events].count("execution_failed") == 1


async def test_reaper_skips_an_execution_locked_by_another_transaction(independent_session):
    """An active worker (or another reaper) holding the row wins; the
    reaper neither blocks on it nor acts on it."""
    message_id = await _execution(independent_session, "locked_user")
    locked = await ExecutionRepository(independent_session).lock_next_stale(
        after_id=0, running_stale_seconds=120, pending_stale_seconds=600
    )
    assert locked is not None and locked.execution.id == message_id

    report = await asyncio.wait_for(recovery.recover_stale_executions(), timeout=10)
    assert report.examined == 0

    # The lock holder is a worker completing the execution after all.
    await ExecutionRepository(independent_session).complete_execution(message_id, None)
    await independent_session.commit()
    assert (await recovery.recover_stale_executions()).examined == 0
    _, execution, _ = await _state(independent_session, message_id)
    assert execution.status == "completed"
    assert execution.recovery_count == 0


async def test_one_pass_is_bounded_by_the_batch_size(independent_session):
    for i in range(3):
        await _execution(independent_session, f"batch_user_{i}")

    assert (await recovery.recover_stale_executions(limit=2)).examined == 2
    assert (await recovery.recover_stale_executions(limit=2)).examined == 1


async def test_a_failing_row_does_not_block_the_rest_of_the_pass(
    independent_session, monkeypatch
):
    first = await _execution(independent_session, "poison_user")
    second = await _execution(independent_session, "healthy_user")
    real = recovery._recover_one

    async def poisoned(session, stale, settings):
        if stale.execution.id == first:
            raise RuntimeError("boom")
        return await real(session, stale, settings)

    monkeypatch.setattr(recovery, "_recover_one", poisoned)
    report = await recovery.recover_stale_executions()

    assert (report.errors, report.requeued) == (1, 1)
    _, poisoned_execution, _ = await _state(independent_session, first)
    assert poisoned_execution.status == "running"  # rolled back, retried next pass
    _, healthy_execution, _ = await _state(independent_session, second)
    assert healthy_execution.recovery_count == 1


# --------------------------------------------------------------------------
# Wiring
# --------------------------------------------------------------------------


def test_reaper_is_scheduled_by_beat_on_the_chat_queue():
    entry = celery_app.conf.beat_schedule["recover-stale-executions"]
    assert entry["task"] == "app.workers.tasks.recover_stale_executions"
    assert entry["task"] in celery_app.tasks
    assert entry["options"]["queue"] == "chat"
    assert entry["schedule"] == get_settings().execution_recovery_interval_seconds
    assert entry["options"]["expires"] > entry["schedule"]


async def test_reaper_celery_task_runs_a_pass_and_reports_counts(independent_session):
    message_id = await _execution(independent_session, "celery_task_user")

    result = await asyncio.to_thread(tasks_module.recover_stale_executions.run)

    assert result["requeued"] == 1
    _, execution, _ = await _state(independent_session, message_id)
    assert execution.recovery_count == 1


def test_lease_must_span_several_heartbeats():
    from app.core.config import ensure_valid_runtime_config

    unsafe = get_settings().model_copy(
        update={
            "execution_heartbeat_interval_seconds": 60.0,
            "execution_stale_after_seconds": 120.0,
        }
    )
    with pytest.raises(RuntimeError, match="EXECUTION_STALE_AFTER_SECONDS"):
        ensure_valid_runtime_config(unsafe)
    ensure_valid_runtime_config(get_settings())

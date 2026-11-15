"""Worker execution boundary: retry re-claim, the per-attempt wall-clock
deadline, and terminal failure state.

The worker runs on Celery's threads pool, where Celery's own time limits
are not enforced; these tests cover the bound that actually applies
(app/workers/tasks.py::_process_chat_message_bounded).
"""
import asyncio
import time
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.clients.llm.base import LLMUsage
from app.clients.llm.exceptions import ProviderRateLimitError, ProviderTimeoutError
from app.core.config import get_settings
from app.domain.conversations.execution_metric_model import ExecutionMetric
from app.domain.conversations.models import MessageRole, MessageStatus
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository
from app.workers import tasks as tasks_module

pytestmark = pytest.mark.asyncio


async def _pending_execution(session, username: str) -> int:
    """A pending assistant message with its execution row and queued
    event, as ChatService leaves them."""
    user = await UserRepository(session).create(username, "hash")
    conversation = await ConversationRepository(session).create(user.id)
    messages = MessageRepository(session)
    await messages.add(
        conversation.id, MessageRole.user.value, "hi", MessageStatus.completed.value
    )
    pending = await messages.add(
        conversation.id, MessageRole.assistant.value, "", MessageStatus.pending.value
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
    await session.commit()
    return pending.id


async def _state(session, message_id: int):
    message = await MessageRepository(session).get_fresh(message_id)
    execution = await ExecutionRepository(session).get_fresh(message_id)
    events = await ExecutionEventRepository(session).get_all_events(message_id)
    return message, execution, events


def _short_deadline(monkeypatch, seconds: float) -> None:
    settings = get_settings().model_copy(
        update={"chat_execution_timeout_seconds": seconds}
    )
    monkeypatch.setattr(tasks_module, "get_settings", lambda: settings)


@pytest.mark.parametrize("error_cls", [ProviderTimeoutError, ProviderRateLimitError])
async def test_retryable_provider_failure_releases_the_claim_so_the_retry_runs(
    independent_session, approving_reviewer, error_cls
):
    """Regression: the first attempt left the execution 'running', so the
    Celery retry failed claim_running, silently returned, and the message
    stayed pending forever."""
    message_id = await _pending_execution(independent_session, "retry_claim_user")

    with patch.object(
        tasks_module.BaseAgent,
        "respond_with_tools",
        new=AsyncMock(side_effect=error_cls("provider slow")),
    ):
        with pytest.raises(error_cls):
            await tasks_module._process_chat_message_async(message_id)

    message, execution, _ = await _state(independent_session, message_id)
    assert message.status == MessageStatus.pending.value
    assert execution.status == "pending"  # claim released, retry can claim

    with patch.object(
        tasks_module.BaseAgent,
        "respond_with_tools",
        new=AsyncMock(return_value=("answer after retry", LLMUsage())),
    ):
        await tasks_module._process_chat_message_async(message_id, retry_count=1)

    message, execution, events = await _state(independent_session, message_id)
    assert message.status == MessageStatus.completed.value
    assert message.content == "answer after retry"
    assert execution.status == "completed"
    assert events[-1].event_type == "execution_completed"
    sequences = [e.sequence for e in events]
    assert sequences == sorted(set(sequences))


async def test_attempt_is_cancelled_at_the_execution_deadline(
    independent_session, monkeypatch
):
    message_id = await _pending_execution(independent_session, "deadline_user")
    _short_deadline(monkeypatch, 0.3)
    observed = {"cancelled": False}

    async def hangs_forever(self, *args, **kwargs):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            observed["cancelled"] = True
            raise

    started = time.monotonic()
    with patch.object(tasks_module.BaseAgent, "respond_with_tools", new=hangs_forever):
        with pytest.raises(tasks_module.ExecutionDeadlineExceeded):
            await tasks_module._process_chat_message_bounded(message_id)

    assert time.monotonic() - started < 5.0
    # The in-flight operation itself was stopped, not left running.
    assert observed["cancelled"] is True


async def test_unrelated_timeout_error_is_not_reported_as_the_execution_deadline(
    monkeypatch,
):
    _short_deadline(monkeypatch, 60.0)

    async def raises_other_timeout(message_id, retry_count=0):
        raise TimeoutError("some other timeout")

    monkeypatch.setattr(
        tasks_module, "_process_chat_message_async", raises_other_timeout
    )
    with pytest.raises(TimeoutError) as excinfo:
        await tasks_module._process_chat_message_bounded(1)
    assert not isinstance(excinfo.value, tasks_module.ExecutionDeadlineExceeded)


async def test_task_marks_everything_failed_when_deadline_is_exceeded_and_does_not_retry(
    independent_session, monkeypatch
):
    """The real Celery task body, run in a worker-style thread."""
    message_id = await _pending_execution(independent_session, "deadline_task_user")
    _short_deadline(monkeypatch, 0.3)

    async def hangs_forever(self, *args, **kwargs):
        await asyncio.sleep(3600)

    task = tasks_module.process_chat_message
    started = time.monotonic()
    with patch.object(
        tasks_module.BaseAgent, "respond_with_tools", new=hangs_forever
    ), patch.object(task, "retry") as retry:
        await asyncio.to_thread(task, message_id)

    assert time.monotonic() - started < 10.0
    retry.assert_not_called()

    message, execution, events = await _state(independent_session, message_id)
    assert message.status == MessageStatus.failed.value
    assert message.error == "Execution exceeded the time limit"
    assert execution.status == "failed"
    assert execution.completed_at is not None
    assert events[-1].event_type == "execution_failed"
    assert events[-1].payload["error_type"] == "ExecutionDeadlineExceeded"

    metric = (
        await independent_session.execute(
            select(ExecutionMetric).where(ExecutionMetric.message_id == message_id)
        )
    ).scalar_one()
    assert metric.status == "failed"


async def test_task_retries_a_provider_timeout_then_fails_terminally_when_exhausted(
    independent_session,
):
    message_id = await _pending_execution(independent_session, "exhausted_user")
    task = tasks_module.process_chat_message

    class _RetryScheduled(Exception):
        pass

    def run_attempt(retries: int):
        # task.run, not task(): Task.__call__ pushes its own fresh request
        # context (retries=0), which would hide the retry count set here.
        task.push_request(retries=retries)
        try:
            task.run(message_id)
        finally:
            task.pop_request()

    with patch.object(
        tasks_module.BaseAgent,
        "respond_with_tools",
        new=AsyncMock(side_effect=ProviderTimeoutError("total deadline")),
    ):
        # Attempt 0: a retry is requested, nothing is terminal yet.
        with patch.object(task, "retry", side_effect=_RetryScheduled()) as retry:
            with pytest.raises(_RetryScheduled):
                await asyncio.to_thread(run_attempt, 0)
            retry.assert_called_once()

        message, execution, _ = await _state(independent_session, message_id)
        assert message.status == MessageStatus.pending.value
        assert execution.status == "pending"

        # Final attempt: retries exhausted -> terminal failure everywhere.
        with patch.object(task, "retry") as retry:
            await asyncio.to_thread(run_attempt, task.max_retries)
            retry.assert_not_called()

    message, execution, events = await _state(independent_session, message_id)
    assert message.status == MessageStatus.failed.value
    assert message.error.startswith("LLM provider unavailable")
    assert execution.status == "failed"
    assert events[-1].event_type == "execution_failed"
    assert events[-1].payload["error_type"] == "ProviderTimeoutError"
    assert events[-1].payload["retry_count"] == task.max_retries


def test_execution_deadline_covers_several_provider_calls():
    """An orchestrated run needs ~6 sequential provider calls; a default
    execution budget smaller than a couple of call deadlines would make
    orchestration impossible by configuration."""
    from app.core.config import Settings

    fields = Settings.model_fields
    per_call = fields["llm_request_total_timeout_seconds"].default
    per_execution = fields["chat_execution_timeout_seconds"].default
    assert per_execution >= 3 * per_call
    assert fields["task_analysis_timeout_seconds"].default <= per_call

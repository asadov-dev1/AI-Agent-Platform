"""Durable execution progress: what the worker records while it runs an
execution, in what order, and that nothing sensitive is persisted."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from app.clients.llm.base import LLMToolResponse, LLMUsage, ToolCall
from app.clients.llm.exceptions import ProviderError
from app.core.event_payload_sanitizer import REDACTED
from app.database.session import get_session_factory
from app.domain.conversations.models import MessageStatus
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.workers import tasks as tasks_module
from tests.execution_fixtures import create_conversation, create_pending_execution, create_user

pytestmark = pytest.mark.asyncio

_SECRET_ARGUMENT = "sk-or-v1-0123456789abcdef0123456789abcdef"
_BEARER = "Bearer abcdefghijklmnopqrstuvwxyz0123456789"


async def _pending(session, username: str) -> int:
    user = await create_user(session, username)
    conversation_id = await create_conversation(session, user)
    return await create_pending_execution(session, user, conversation_id)


async def _events(session, execution_id: int):
    return await ExecutionEventRepository(session).get_all_events(execution_id)


def _scripted_provider(tool_calls: list[ToolCall], final: str = "the answer"):
    """A provider client class whose first tool-enabled completion asks
    for ``tool_calls`` and whose second returns ``final`` -- the real
    BaseAgent / ToolExecutor / tools run against it."""

    class ScriptedProvider:
        calls = 0

        def __init__(self, *args, **kwargs):
            pass

        async def complete_with_tools(self, messages, tools, temperature=None, model=None):
            type(self).calls += 1
            if type(self).calls == 1:
                return LLMToolResponse(tool_calls=tool_calls), LLMUsage()
            return LLMToolResponse(content=final), LLMUsage()

        async def complete(self, messages, temperature=None, model=None, max_tokens=None):
            return final, LLMUsage()

    return ScriptedProvider


async def test_worker_records_ordered_lifecycle_and_tool_progress(
    independent_session, approving_reviewer, monkeypatch
):
    execution_id = await _pending(independent_session, "progress_user")
    monkeypatch.setattr(
        tasks_module,
        "OpenRouterClient",
        _scripted_provider(
            [
                ToolCall(id="c1", tool_id="calculator", arguments={"expression": "7 * 6"}),
                ToolCall(id="c2", tool_id="calculator", arguments={"expression": "7 *"}),
            ]
        ),
    )

    await tasks_module._process_chat_message_async(execution_id)

    events = await _events(independent_session, execution_id)
    assert [e.event_type for e in events] == [
        "execution_queued",
        "agent_selected",
        "execution_started",
        "tool_started",
        "tool_completed",
        "tool_started",
        "tool_failed",
        "message_update",
        "execution_completed",
    ]
    # Strictly increasing, gap-free, and every event is timestamped.
    assert [e.sequence for e in events] == list(range(1, len(events) + 1))
    assert all(e.created_at is not None for e in events)
    assert all(e.payload["execution_id"] == execution_id for e in events if e.event_type != "message_update")

    started, completed, started_2, failed = events[3:7]
    assert started.payload["tool_id"] == "calculator"
    assert started.payload["arguments"] == {"expression": "7 * 6"}
    assert completed.payload["result"] == "42"  # the real tool ran
    assert completed.payload["error"] is None
    assert completed.payload["duration_ms"] >= 0
    # A start and its outcome are paired by call_index.
    assert started.payload["call_index"] == completed.payload["call_index"] == 1
    assert started_2.payload["call_index"] == failed.payload["call_index"] == 2
    assert failed.payload["error"]

    assert events[2].payload["agent_id"] == "general_agent"
    assert events[-1].payload["final_status"] == "completed"
    assert events[-2].payload["content"] == "the answer"

    execution = await ExecutionRepository(independent_session).get_fresh(execution_id)
    assert execution.status == "completed"
    assert execution.started_at is not None and execution.completed_at is not None


async def test_tool_arguments_and_results_are_sanitized_before_they_are_stored(
    independent_session, approving_reviewer, monkeypatch
):
    execution_id = await _pending(independent_session, "redaction_user")
    monkeypatch.setattr(
        tasks_module,
        "OpenRouterClient",
        _scripted_provider(
            [
                ToolCall(
                    id="c1",
                    tool_id="calculator",
                    arguments={
                        "expression": "1 + 1",
                        "api_key": _SECRET_ARGUMENT,
                        "note": f"use Authorization: {_BEARER}",
                        "system_prompt": "You are the hidden internal coder persona.",
                    },
                )
            ]
        ),
    )

    await tasks_module._process_chat_message_async(execution_id)

    # Read the raw stored JSON, not a re-sanitized API view.
    from sqlalchemy import text

    rows = (
        await independent_session.execute(
            text(
                "SELECT event_type, payload::text FROM execution_events "
                "WHERE execution_id = :e AND event_type LIKE 'tool_%' ORDER BY sequence"
            ),
            {"e": execution_id},
        )
    ).all()
    assert [r[0] for r in rows][0] == "tool_started"
    stored = " ".join(r[1] for r in rows)
    assert _SECRET_ARGUMENT not in stored
    assert _BEARER.split()[1] not in stored
    assert "hidden internal coder persona" not in stored
    arguments = json.loads(rows[0][1])["arguments"]
    assert arguments["api_key"] == REDACTED
    assert arguments["system_prompt"] == REDACTED
    assert arguments["expression"] == "1 + 1"


async def test_tool_call_denied_by_agent_permissions_is_recorded_as_failed_without_a_start(
    independent_session, approving_reviewer, monkeypatch
):
    execution_id = await _pending(independent_session, "denied_tool_user")
    monkeypatch.setattr(
        tasks_module,
        "OpenRouterClient",
        _scripted_provider([ToolCall(id="c1", tool_id="shell_exec", arguments={"cmd": "id"})]),
    )

    await tasks_module._process_chat_message_async(execution_id)

    events = await _events(independent_session, execution_id)
    tool_events = [e for e in events if e.event_type.startswith("tool_")]
    assert [e.event_type for e in tool_events] == ["tool_failed"]
    assert tool_events[0].payload["tool_id"] == "shell_exec"
    assert tool_events[0].payload["duration_ms"] is None
    assert events[-1].event_type == "execution_completed"


async def test_provider_failure_records_a_sanitized_execution_failed_event(
    independent_session, approving_reviewer
):
    execution_id = await _pending(independent_session, "provider_fail_user")

    with patch.object(
        tasks_module.BaseAgent,
        "respond_with_tools",
        new=AsyncMock(side_effect=ProviderError(f"upstream rejected {_BEARER}")),
    ):
        await tasks_module._process_chat_message_async(execution_id)

    events = await _events(independent_session, execution_id)
    assert [e.event_type for e in events] == [
        "execution_queued",
        "agent_selected",
        "execution_started",
        "execution_failed",
    ]
    failed = events[-1].payload
    assert failed["error_type"] == "ProviderError"
    assert _BEARER.split()[1] not in failed["error_message"]
    assert REDACTED in failed["error_message"]

    message = await MessageRepository(independent_session).get_fresh(execution_id)
    assert message.status == MessageStatus.failed.value
    execution = await ExecutionRepository(independent_session).get_fresh(execution_id)
    assert execution.status == "failed" and execution.completed_at is not None


async def test_concurrent_appends_never_drop_or_duplicate_a_sequence(independent_session):
    """Two writers (worker and reaper, say) appending to one execution at
    the same moment: every event must land, each on its own sequence."""
    execution_id = await _pending(independent_session, "append_race_user")
    factory = get_session_factory()
    writers = 12

    async def writer(index: int) -> int:
        async with factory() as session:
            sequence = await ExecutionEventRepository(session).append(
                execution_id, "tool_started", {"execution_id": execution_id, "call_index": index}
            )
            await asyncio.sleep(0.01)  # hold the transaction open across the others
            await session.commit()
            return sequence

    sequences = await asyncio.gather(*(writer(i) for i in range(writers)))

    assert sorted(sequences) == list(range(3, 3 + writers))
    events = await _events(independent_session, execution_id)
    assert [e.sequence for e in events] == list(range(1, 3 + writers))
    assert sorted(e.payload["call_index"] for e in events[2:]) == list(range(writers))

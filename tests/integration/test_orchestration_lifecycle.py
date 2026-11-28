"""Multi-agent orchestration lifecycle through the real chat worker.

Real worker task, real PostgreSQL event log, real MultiAgentOrchestrator;
only the provider client is scripted. Covers what the activation tests do
not: per-agent progress events, partial failure, a failed synthesis, a
recovered attempt that must not re-run finished specialists, and a cancel
that lands between two specialists.
"""
import json
from unittest.mock import patch

import pytest

from app.clients.llm.base import LLMToolResponse, LLMUsage
from app.clients.llm.exceptions import ProviderError
from app.domain.conversations.models import MessageRole, MessageStatus
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.task_analysis_repository import TaskAnalysisRepository
from app.repositories.user_repository import UserRepository
from app.schemas.task_analysis import ComplexityLevel, RiskLevel, TaskAnalysisResult, TaskCategory
from app.workers import tasks as tasks_module

pytestmark = pytest.mark.asyncio

_USAGE = LLMUsage(input_tokens=10, output_tokens=5, total_tokens=15)
_SYNTHESIS_MARK = "synthesizing a final answer"


async def _seed(session, name):
    user = await UserRepository(session).create(name, "hash")
    conversation = await ConversationRepository(session).create(user.id)
    messages = MessageRepository(session)
    user_message = await messages.add(
        conversation.id, MessageRole.user.value, "research and build it", MessageStatus.completed.value
    )
    await TaskAnalysisRepository(session).create(
        user_message.id,
        TaskAnalysisResult(
            task_category=TaskCategory.coding,
            complexity=ComplexityLevel.high,
            required_agents=["research_agent", "coder"],
            estimated_risk_level=RiskLevel.medium,
        ),
    )
    pending = await messages.add(
        conversation.id, MessageRole.assistant.value, "", MessageStatus.pending.value,
        selected_agent_id="coder_agent", selected_model="test/model",
    )
    await ExecutionRepository(session).create(
        execution_id=pending.id, conversation_id=conversation.id, user_id=user.id, status="pending"
    )
    await ExecutionEventRepository(session).add(
        execution_id=pending.id, sequence=1, event_type="execution_queued",
        payload={"execution_id": pending.id},
    )
    await session.commit()
    return user, pending


def _provider(behaviour):
    """behaviour(call_number, is_synthesis) -> text, or raises."""
    calls = []

    async def complete_with_tools(self, messages, tools, temperature=None, model=None, on_text=None):
        is_synthesis = _SYNTHESIS_MARK in messages[-1]["content"] or any(
            _SYNTHESIS_MARK in m["content"] for m in messages
        )
        calls.append("synthesis" if is_synthesis else messages[0]["content"][:40])
        return LLMToolResponse(content=await behaviour(len(calls), is_synthesis)), _USAGE

    async def complete(self, messages, temperature=None, model=None, max_tokens=None, on_text=None):
        return json.dumps({"passed": True, "feedback": ""}), _USAGE

    client = tasks_module.OpenRouterClient
    return calls, (
        patch.object(client, "complete_with_tools", new=complete_with_tools),
        patch.object(client, "complete", new=complete),
    )


async def _events(session, execution_id):
    return await ExecutionEventRepository(session).get_all_events(execution_id)


async def test_partial_failure_is_reported_not_hidden(independent_session):
    _user, pending = await _seed(independent_session, "orch_partial")

    async def behaviour(n, is_synthesis):
        if n == 1:
            raise ProviderError("research provider down")
        return "synthesized" if is_synthesis else f"contribution {n}"

    calls, (p1, p2) = _provider(behaviour)
    with p1, p2:
        await tasks_module._process_chat_message_async(pending.id)

    message = await MessageRepository(independent_session).get_fresh(pending.id)
    events = await _events(independent_session, pending.id)
    contributions = [e.payload for e in events if e.event_type == "execution_contribution"]
    assert [(c["agent_id"], c["error"] is not None) for c in contributions] == [
        ("research_agent", True), ("coder_agent", False)
    ]
    started = [e.payload for e in events if e.event_type == "agent_started"]
    assert [(s["agent_id"], s["position"], s["total"]) for s in started] == [
        ("research_agent", 1, 2), ("coder_agent", 2, 2)
    ]
    completed = events[-1]
    assert completed.event_type == "execution_completed"
    assert completed.payload["partial"] is True
    assert completed.payload["failed_agent_ids"] == ["research_agent"]
    assert message.status == MessageStatus.completed.value
    assert message.content == "synthesized"


async def test_failed_synthesis_is_marked_degraded(independent_session):
    _user, pending = await _seed(independent_session, "orch_synth")

    async def behaviour(n, is_synthesis):
        if is_synthesis:
            raise ProviderError("synthesis down")
        return f"contribution {n}"

    _calls, (p1, p2) = _provider(behaviour)
    with p1, p2:
        await tasks_module._process_chat_message_async(pending.id)

    completed = (await _events(independent_session, pending.id))[-1]
    assert completed.event_type == "execution_completed"
    assert completed.payload["partial"] is True
    assert completed.payload["degraded"] == ["synthesis_failed"]
    message = await MessageRepository(independent_session).get_fresh(pending.id)
    assert "contribution 1" in message.content and "contribution 2" in message.content


async def test_all_agents_failing_fails_the_execution(independent_session):
    _user, pending = await _seed(independent_session, "orch_allfail")

    async def behaviour(n, is_synthesis):
        raise ProviderError("down")

    calls, (p1, p2) = _provider(behaviour)
    with p1, p2:
        await tasks_module._process_chat_message_async(pending.id)

    assert "synthesis" not in calls
    events = await _events(independent_session, pending.id)
    assert events[-1].event_type == "execution_failed"
    assert events[-1].payload["error_type"] == "AllAgentsFailed"
    execution = await ExecutionRepository(independent_session).get_fresh(pending.id)
    assert execution.status == "failed"


async def test_recovered_attempt_reuses_persisted_contributions(independent_session):
    """An earlier attempt persisted research_agent's contribution and then
    died. The recovered attempt must not run research_agent (or its tools)
    again, and the synthesis must still see that contribution."""
    _user, pending = await _seed(independent_session, "orch_resume")
    events_repo = ExecutionEventRepository(independent_session)
    await events_repo.append(
        pending.id, "execution_contribution",
        {"execution_id": pending.id, "agent_id": "research_agent", "agent_name": "Research",
         "position": 1, "contribution": "earlier research result", "error": None},
    )
    await independent_session.commit()

    synthesis_inputs = []

    async def behaviour(n, is_synthesis):
        return "final" if is_synthesis else f"contribution {n}"

    calls, (p1, p2) = _provider(behaviour)
    with p1, p2:
        original = tasks_module.OpenRouterClient.complete_with_tools

        async def spy(self, messages, tools, **kw):
            if any(_SYNTHESIS_MARK in m["content"] for m in messages):
                synthesis_inputs.append(messages[-1]["content"])
            return await original(self, messages, tools, **kw)

        with patch.object(tasks_module.OpenRouterClient, "complete_with_tools", new=spy):
            await tasks_module._process_chat_message_async(pending.id)

    assert len(calls) == 2  # coder_agent + synthesis; research_agent not re-run
    assert "earlier research result" in synthesis_inputs[0]
    events = await _events(independent_session, pending.id)
    assert [e.payload["agent_id"] for e in events if e.event_type == "agent_started"] == [
        "coder_agent"
    ]
    assert events[-1].event_type == "execution_completed"
    assert "partial" not in events[-1].payload


async def test_cancel_between_agents_stops_before_the_next_agent(independent_session):
    user, pending = await _seed(independent_session, "orch_cancel")

    async def behaviour(n, is_synthesis):
        if n == 1:
            # The user cancels while the first specialist is running.
            from app.database.session import new_worker_session_context

            async with new_worker_session_context() as other:
                assert await ExecutionRepository(other).cancel_open(pending.id, user.id)
                await MessageRepository(other).fail_pending(pending.id, "Cancelled by user")
                await other.commit()
        return f"contribution {n}"

    calls, (p1, p2) = _provider(behaviour)
    with p1, p2:
        await _run_tolerating_lease_loss(pending.id)

    assert len(calls) == 1  # coder_agent and synthesis never ran
    events = await _events(independent_session, pending.id)
    assert [e.payload["agent_id"] for e in events if e.event_type == "agent_started"] == [
        "research_agent"
    ]
    assert not [e for e in events if e.event_type == "execution_completed"]
    execution = await ExecutionRepository(independent_session).get_fresh(pending.id)
    assert execution.status == "cancelled"


async def _run_tolerating_lease_loss(message_id):
    from app.workers.execution_recovery import ExecutionLeaseLost

    try:
        await tasks_module._process_chat_message_async(message_id)
    except ExecutionLeaseLost:
        pass

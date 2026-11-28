"""Deterministic proof of WHEN the worker orchestrates.

Real worker task, real persisted TaskAnalysis, real
MultiAgentOrchestrator / SelfReviewingExecutor; only the provider
client's two methods are scripted. A previous live chat test was
classified `medium` and therefore never exercised orchestration -- these
tests pin the activation rule on both sides.
"""
import json
from unittest.mock import patch

import pytest
from sqlalchemy import text

from app.clients.llm.base import LLMToolResponse, LLMUsage
from app.domain.conversations.models import MessageRole, MessageStatus
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.task_analysis_repository import TaskAnalysisRepository
from app.repositories.user_repository import UserRepository
from app.schemas.task_analysis import (
    ComplexityLevel,
    RiskLevel,
    TaskAnalysisResult,
    TaskCategory,
)
from app.workers import tasks as tasks_module

pytestmark = pytest.mark.asyncio

_CALL_USAGE = LLMUsage(input_tokens=10, output_tokens=5, total_tokens=15)


class _ScriptedProvider:
    """Stands in for OpenRouterClient.complete / complete_with_tools and
    records which system prompt (i.e. which agent) made each call."""

    def __init__(self):
        self.tool_calls_system_prompts: list[str] = []
        self.review_calls = 0

    def patches(self):
        provider = self

        async def complete_with_tools(self, messages, tools, temperature=None, model=None, on_text=None):
            provider.tool_calls_system_prompts.append(messages[0]["content"])
            n = len(provider.tool_calls_system_prompts)
            return LLMToolResponse(content=f"generation {n}"), _CALL_USAGE

        async def complete(self, messages, temperature=None, model=None, max_tokens=None, on_text=None):
            provider.review_calls += 1
            return json.dumps({"passed": True, "feedback": ""}), _CALL_USAGE

        client = tasks_module.OpenRouterClient
        return (
            patch.object(client, "complete_with_tools", new=complete_with_tools),
            patch.object(client, "complete", new=complete),
        )


async def _run_worker(session, *, complexity, required_agents, category=TaskCategory.coding):
    user = await UserRepository(session).create(f"orch_{complexity.value}", "hash")
    conversation = await ConversationRepository(session).create(user.id)
    messages = MessageRepository(session)
    user_message = await messages.add(
        conversation.id,
        MessageRole.user.value,
        "design and build the feature",
        MessageStatus.completed.value,
    )
    await TaskAnalysisRepository(session).create(
        user_message.id,
        TaskAnalysisResult(
            task_category=category,
            complexity=complexity,
            required_agents=required_agents,
            estimated_risk_level=RiskLevel.medium,
        ),
    )
    pending = await messages.add(
        conversation.id,
        MessageRole.assistant.value,
        "",
        MessageStatus.pending.value,
        selected_agent_id="coder_agent",
        selected_model="test/model",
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

    provider = _ScriptedProvider()
    orchestrator_runs = []
    real_run = tasks_module.MultiAgentOrchestrator.run

    async def spying_run(self, history, agent_ids, *args, **kwargs):
        orchestrator_runs.append(list(agent_ids))
        return await real_run(self, history, agent_ids, *args, **kwargs)

    tools_patch, complete_patch = provider.patches()
    with tools_patch, complete_patch, patch.object(
        tasks_module.MultiAgentOrchestrator, "run", new=spying_run
    ):
        await tasks_module._process_chat_message_async(pending.id)

    message = await messages.get_fresh(pending.id)
    execution = await ExecutionRepository(session).get_fresh(pending.id)
    events = await ExecutionEventRepository(session).get_all_events(pending.id)
    usage_rows = (
        await session.execute(
            text(
                "SELECT input_tokens, output_tokens, total_tokens "
                "FROM usage_records WHERE message_id = :m"
            ),
            {"m": pending.id},
        )
    ).all()
    return provider, orchestrator_runs, message, execution, events, usage_rows


async def test_high_complexity_multi_agent_task_orchestrates(independent_session):
    provider, runs, message, execution, events, usage_rows = await _run_worker(
        independent_session,
        complexity=ComplexityLevel.high,
        required_agents=["research_agent", "coder"],
    )

    assert runs == [["research_agent", "coder_agent"]]
    # 2 specialist contributions + 1 synthesis, each a distinct agent call.
    assert len(provider.tool_calls_system_prompts) == 3
    assert provider.tool_calls_system_prompts[0] != provider.tool_calls_system_prompts[1]
    assert provider.review_calls == 1

    assert message.status == MessageStatus.completed.value
    assert message.content == "generation 3"  # the synthesis, not a contribution
    assert execution.status == "completed"

    assert [e.event_type for e in events] == [
        "execution_queued",
        "execution_started",
        "agent_selected",  # the specialists chosen for orchestration
        "agent_started",
        "execution_contribution",
        "agent_started",
        "execution_contribution",
        "message_update",
        "execution_completed",
    ]
    selection = events[2].payload
    assert selection["role"] == "orchestration"
    assert selection["agent_ids"] == ["research_agent", "coder_agent"]
    contributions = [e for e in events if e.event_type == "execution_contribution"]
    assert [c.payload["agent_id"] for c in contributions] == [
        "research_agent",
        "coder_agent",
    ]
    assert [c.payload["contribution"] for c in contributions] == [
        "generation 1",
        "generation 2",
    ]
    assert "partial" not in events[-1].payload

    # Usage of all three generations is persisted for the execution.
    assert [tuple(r) for r in usage_rows] == [(30, 15, 45)]


@pytest.mark.parametrize("complexity", [ComplexityLevel.medium, ComplexityLevel.low])
async def test_medium_and_low_complexity_never_orchestrate(independent_session, complexity):
    """Same multi-agent analysis as the high case; only complexity
    differs. The single-agent + self-review path must run instead."""
    provider, runs, message, execution, events, usage_rows = await _run_worker(
        independent_session,
        complexity=complexity,
        required_agents=["research_agent", "coder"],
    )

    assert runs == []
    assert len(provider.tool_calls_system_prompts) == 1
    assert provider.review_calls == 1

    assert message.status == MessageStatus.completed.value
    assert message.content == "generation 1"
    assert execution.status == "completed"
    assert [e.event_type for e in events] == [
        "execution_queued",
        "execution_started",
        "message_update",
        "execution_completed",
    ]
    assert len(usage_rows) == 1


async def test_high_complexity_with_a_single_matching_agent_does_not_orchestrate(
    independent_session,
):
    provider, runs, message, _execution, events, _usage = await _run_worker(
        independent_session,
        complexity=ComplexityLevel.high,
        required_agents=["coder"],
    )

    assert runs == []
    assert len(provider.tool_calls_system_prompts) == 1
    assert message.status == MessageStatus.completed.value
    assert not [e for e in events if e.event_type == "execution_contribution"]

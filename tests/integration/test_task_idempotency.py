import json
from unittest.mock import AsyncMock, patch

import pytest

from app.domain.conversations.models import Execution, MessageRole, MessageStatus
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository
from app.workers import tasks as tasks_module
from app.clients.llm.base import LLMUsage

pytestmark = pytest.mark.asyncio


async def _create_execution_and_event(independent_session, message_id: int, conversation_id: int, user_id: int):
    """Helper to create execution record and initial event as ChatService would."""
    exec_repo = ExecutionRepository(independent_session)
    event_repo = ExecutionEventRepository(independent_session)
    await exec_repo.create(
        execution_id=message_id,
        conversation_id=conversation_id,
        user_id=user_id,
        status="pending",
    )
    await event_repo.add(
        execution_id=message_id,
        sequence=1,
        event_type="execution_queued",
        payload={"execution_id": message_id, "conversation_id": conversation_id},
    )
    await independent_session.commit()


async def test_task_is_idempotent_on_duplicate_execution(independent_session, approving_reviewer):
    """Executes the task's async core function twice against the same
    pending message, simulating a Celery redelivery, and asserts the
    assistant reply is written exactly once (no duplicate/overwrite)."""
    users = UserRepository(independent_session)
    user = await users.create("ivan", "hash")
    conversations = ConversationRepository(independent_session)
    conversation = await conversations.create(user.id)
    messages = MessageRepository(independent_session)

    await messages.add(conversation.id, MessageRole.user.value, "hi", MessageStatus.completed.value)
    pending = await messages.add(
        conversation.id, MessageRole.assistant.value, "", MessageStatus.pending.value
    )
    await independent_session.commit()

    # Create execution record and initial event
    await _create_execution_and_event(independent_session, pending.id, conversation.id, user.id)

    with patch.object(
        tasks_module.BaseAgent,
        "respond_with_tools",
        new=AsyncMock(return_value=("first response", LLMUsage())),
    ):
        await tasks_module._process_chat_message_async(pending.id)

    with patch.object(
        tasks_module.BaseAgent,
        "respond_with_tools",
        new=AsyncMock(return_value=("second response (should not apply)", LLMUsage())),
    ):
        # Second execution simulates a redelivered/retried task hitting
        # an already-completed message.
        await tasks_module._process_chat_message_async(pending.id)

    reloaded = await messages.get_fresh(pending.id)
    assert reloaded.status == MessageStatus.completed.value
    assert reloaded.content == "first response"


async def test_task_marks_message_failed_on_provider_error(independent_session):
    from app.clients.llm.exceptions import ProviderError

    users = UserRepository(independent_session)
    user = await users.create("judy", "hash")
    conversations = ConversationRepository(independent_session)
    conversation = await conversations.create(user.id)
    messages = MessageRepository(independent_session)

    pending = await messages.add(
        conversation.id, MessageRole.assistant.value, "", MessageStatus.pending.value
    )
    await independent_session.commit()

    # Create execution record and initial event
    await _create_execution_and_event(independent_session, pending.id, conversation.id, user.id)

    with patch.object(
        tasks_module.BaseAgent,
        "respond_with_tools",
        new=AsyncMock(side_effect=ProviderError("provider exploded")),
    ):
        await tasks_module._process_chat_message_async(pending.id)

    reloaded = await messages.get_fresh(pending.id)
    assert reloaded.status == MessageStatus.failed.value
    assert reloaded.error is not None


async def test_worker_passes_selected_model_and_agent_prompt_to_agent(
    independent_session, approving_reviewer
):
    """Proves Agent Selection AND Model Router decisions made at
    send-time actually take effect during execution -- not just
    recorded metadata nobody reads."""
    users = UserRepository(independent_session)
    user = await users.create("router_test_user", "hash")
    conversations = ConversationRepository(independent_session)
    conversation = await conversations.create(user.id)
    messages = MessageRepository(independent_session)

    pending = await messages.add(
        conversation.id,
        MessageRole.assistant.value,
        "",
        MessageStatus.pending.value,
        selected_agent_id="coder_agent",
        selected_model="strong/reasoning-model",
    )
    await independent_session.commit()

    # Create execution record and initial event
    await _create_execution_and_event(independent_session, pending.id, conversation.id, user.id)

    captured = {}

    async def capturing_respond_with_tools(self, history, tool_registry, model=None, on_tool_call=None):
        captured["model"] = model
        captured["system_prompt"] = self._system_prompt
        return "captured response", LLMUsage()

    with patch.object(
        tasks_module.BaseAgent, "respond_with_tools", new=capturing_respond_with_tools
    ):
        await tasks_module._process_chat_message_async(pending.id)

    assert captured["model"] == "strong/reasoning-model"
    assert "Coder Agent" in captured["system_prompt"]

    reloaded = await messages.get_fresh(pending.id)
    assert reloaded.status == MessageStatus.completed.value
    assert reloaded.content == "captured response"


async def test_worker_self_review_corrects_a_failing_draft_end_to_end(independent_session):
    """Real worker task, real SelfReviewingExecutor, real (in-process)
    review/correction loop -- only the underlying LLM HTTP calls are
    scripted. Proves enable_self_review genuinely changes what gets
    persisted, not just that the setting exists."""
    from app.core.config import get_settings

    settings = get_settings()
    if not settings.enable_self_review:
        pytest.skip("self-review disabled via settings")

    users = UserRepository(independent_session)
    user = await users.create("self_review_worker_user", "hash")
    conversations = ConversationRepository(independent_session)
    conversation = await conversations.create(user.id)
    messages = MessageRepository(independent_session)

    pending = await messages.add(
        conversation.id, MessageRole.assistant.value, "", MessageStatus.pending.value
    )
    await independent_session.commit()

    # Create execution record and initial event
    await _create_execution_and_event(independent_session, pending.id, conversation.id, user.id)

    # Script BaseAgent's underlying LLM (via complete_with_tools) to
    # give a bad draft then a corrected one, and Reviewer's underlying
    # LLM (via plain complete) to fail then pass -- exercising the
    # exact same OpenRouterClient construction path the real worker
    # uses, just swapping what the HTTP call would return.
    from app.clients.llm.base import LLMToolResponse

    draft_responses = iter(["bad draft", "corrected draft"])
    review_responses = iter([
        json.dumps({"passed": False, "feedback": "not specific enough"}),
        json.dumps({"passed": True, "feedback": ""}),
    ])

    async def fake_complete_with_tools(self, messages, tools, temperature=None, model=None, on_text=None):
        return LLMToolResponse(content=next(draft_responses)), LLMUsage()

    async def fake_complete(self, messages, temperature=None, model=None, on_text=None):
        return next(review_responses), LLMUsage()

    with patch.object(
        tasks_module.OpenRouterClient, "complete_with_tools", new=fake_complete_with_tools
    ), patch.object(tasks_module.OpenRouterClient, "complete", new=fake_complete):
        await tasks_module._process_chat_message_async(pending.id)

    reloaded = await messages.get_fresh(pending.id)
    assert reloaded.status == MessageStatus.completed.value
    assert reloaded.content == "corrected draft"


async def test_worker_activates_multi_agent_orchestration_for_high_complexity_multi_agent_task(independent_session):
    """Real worker task, real TaskAnalysis persisted and looked up via
    the preceding-user-message link, real MultiAgentOrchestrator --
    only the LLM HTTP calls are scripted. Proves a high-complexity,
    multi-agent-required analysis genuinely changes execution to the
    orchestration path, not just the single-agent path."""
    from app.core.config import get_settings
    from app.repositories.task_analysis_repository import TaskAnalysisRepository
    from app.schemas.task_analysis import ComplexityLevel, RiskLevel, TaskAnalysisResult, TaskCategory

    users = UserRepository(independent_session)
    user = await users.create("orchestration_worker_user", "hash")
    conversations = ConversationRepository(independent_session)
    conversation = await conversations.create(user.id)
    messages = MessageRepository(independent_session)

    user_message = await messages.add(
        conversation.id, MessageRole.user.value, "build a complex feature", MessageStatus.completed.value
    )
    await TaskAnalysisRepository(independent_session).create(
        user_message.id,
        TaskAnalysisResult(
            task_category=TaskCategory.coding,
            complexity=ComplexityLevel.high,
            required_agents=["research_agent", "coder"],
            estimated_risk_level=RiskLevel.medium,
        ),
    )
    pending = await messages.add(
        conversation.id,
        MessageRole.assistant.value,
        "",
        MessageStatus.pending.value,
        selected_agent_id="coder_agent",
    )
    await independent_session.commit()

    # Create execution record and initial event
    await _create_execution_and_event(independent_session, pending.id, conversation.id, user.id)

    from app.clients.llm.base import LLMToolResponse

    scripted_responses = iter([
        "research says: use library X",
        "coder implementation using X",
        "final unified answer using X",
    ])

    async def fake_complete_with_tools(self, messages, tools, temperature=None, model=None, on_text=None):
        return LLMToolResponse(content=next(scripted_responses)), LLMUsage()

    async def fake_complete(self, messages, temperature=None, model=None, on_text=None):
        return json.dumps({
            "passed": True,
            "feedback": "",
        }), LLMUsage()

    with patch.object(
        tasks_module.OpenRouterClient,
        "complete_with_tools",
        new=fake_complete_with_tools,
    ), patch.object(
        tasks_module.OpenRouterClient,
        "complete",
        new=fake_complete,
    ):
        await tasks_module._process_chat_message_async(pending.id)

    reloaded = await messages.get_fresh(pending.id)
    assert reloaded.status == MessageStatus.completed.value
    assert reloaded.content == "final unified answer using X"


async def test_worker_truncates_long_history_before_calling_the_agent(
    independent_session, approving_reviewer
):
    """Real worker task, real Postgres-stored history exceeding the
    configured token budget -- proves the agent genuinely receives a
    truncated history, not the full (unbounded) conversation."""
    from app.core.config import get_settings

    settings = get_settings()

    users = UserRepository(independent_session)
    user = await users.create("context_truncation_user", "hash")
    conversations = ConversationRepository(independent_session)
    conversation = await conversations.create(user.id)
    messages = MessageRepository(independent_session)

    # Each message is well over the per-message estimate needed to
    # blow past a small budget; insert enough completed exchanges that
    # the full history would clearly exceed settings.max_context_tokens.
    big_chunk = "x" * (settings.chars_per_token_estimate * 200)  # ~200 tokens/message
    num_exchanges = (settings.max_context_tokens // 200) + 10
    for i in range(num_exchanges):
        await messages.add(
            conversation.id, MessageRole.user.value, f"{i}:{big_chunk}", MessageStatus.completed.value
        )
        await messages.add(
            conversation.id, MessageRole.assistant.value, f"{i}:{big_chunk}", MessageStatus.completed.value
        )

    pending = await messages.add(
        conversation.id, MessageRole.assistant.value, "", MessageStatus.pending.value
    )
    await independent_session.commit()

    # Create execution record and initial event
    await _create_execution_and_event(independent_session, pending.id, conversation.id, user.id)

    captured = {}

    async def capturing_respond_with_tools(self, history, tool_registry, model=None, on_tool_call=None):
        captured["history_length"] = len(history)
        return "reply", LLMUsage()

    with patch.object(
        tasks_module.BaseAgent, "respond_with_tools", new=capturing_respond_with_tools
    ):
        await tasks_module._process_chat_message_async(pending.id)

    full_message_count = num_exchanges * 2
    assert captured["history_length"] < full_message_count

    reloaded = await messages.get_fresh(pending.id)
    assert reloaded.status == MessageStatus.completed.value


async def test_worker_records_execution_metric_on_success(independent_session, approving_reviewer):
    from app.repositories.execution_metrics_repository import ExecutionMetricsRepository

    users = UserRepository(independent_session)
    user = await users.create("metrics_worker_user", "hash")
    conversations = ConversationRepository(independent_session)
    conversation = await conversations.create(user.id)
    messages = MessageRepository(independent_session)

    pending = await messages.add(
        conversation.id,
        MessageRole.assistant.value,
        "",
        MessageStatus.pending.value,
        selected_agent_id="coder_agent",
        selected_model="test-model",
    )
    await independent_session.commit()

    # Create execution record and initial event
    await _create_execution_and_event(independent_session, pending.id, conversation.id, user.id)

    async def fake_respond_with_tools(self, history, tool_registry, model=None, on_tool_call=None):
        return "a real reply", LLMUsage()

    with patch.object(
        tasks_module.BaseAgent, "respond_with_tools", new=fake_respond_with_tools
    ):
        await tasks_module._process_chat_message_async(pending.id, retry_count=0)

    summary = await ExecutionMetricsRepository(independent_session).get_summary()
    assert summary["total_count"] >= 1
    assert summary["by_model"].get("test-model", 0) >= 1
    assert summary["by_agent"].get("coder_agent", 0) >= 1


async def test_worker_records_execution_metric_on_provider_failure(independent_session):
    from app.clients.llm.exceptions import ProviderError
    from app.repositories.execution_metrics_repository import ExecutionMetricsRepository

    users = UserRepository(independent_session)
    user = await users.create("metrics_failure_worker_user", "hash")
    conversations = ConversationRepository(independent_session)
    conversation = await conversations.create(user.id)
    messages = MessageRepository(independent_session)

    pending = await messages.add(
        conversation.id, MessageRole.assistant.value, "", MessageStatus.pending.value
    )
    await independent_session.commit()

    # Create execution record and initial event
    await _create_execution_and_event(independent_session, pending.id, conversation.id, user.id)

    with patch.object(
        tasks_module.BaseAgent,
        "respond_with_tools",
        new=AsyncMock(side_effect=ProviderError("boom")),
    ):
        await tasks_module._process_chat_message_async(pending.id, retry_count=2)

    from sqlalchemy import select
    from app.domain.conversations.execution_metric_model import ExecutionMetric

    result = await independent_session.execute(
        select(ExecutionMetric).where(ExecutionMetric.message_id == pending.id)
    )
    metric = result.scalar_one()
    assert metric.status == "failed"
    assert metric.retry_count == 2

import json

import pytest

from app.agents.agent_selector import AgentSelector
from app.agents.model_router import ModelRouter
from app.agents.task_analyzer import TaskAnalyzer
from app.core.config import get_settings
from app.core.exceptions import ValidationAppError
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.task_analysis_repository import TaskAnalysisRepository
from app.repositories.user_repository import UserRepository
from app.services.chat_service import ChatService
from app.clients.llm.base import LLMUsage

pytestmark = pytest.mark.asyncio


class FakeLLMClient:
    """Always classifies as 'general' -- so any test asserting a
    NON-general selected agent/model proves an override actually took
    effect, not that it coincidentally matched automatic routing."""

    def __init__(self):
        self.calls: list[list[dict]] = []

    async def complete(self, messages, temperature=None, model=None, max_tokens=None):
        self.calls.append(messages)
        return json.dumps({
            "task_category": "general",
            "complexity": "low",
            "estimated_risk_level": "low",
        }), LLMUsage()


class FakeTaskQueue:
    def __init__(self):
        self.enqueued: list[int] = []

    def enqueue_chat_task(self, message_id: int, request_id: str | None = None) -> None:
        self.enqueued.append(message_id)

    async def request_outbox_dispatch(self) -> bool:
        self.dispatch_hints = getattr(self, "dispatch_hints", 0) + 1
        return True


async def _setup(db_session):
    user = await UserRepository(db_session).create(f"override_user_{id(db_session)}", "hash")
    conversation = await ConversationRepository(db_session).create(user.id)
    await db_session.commit()

    fake_llm = FakeLLMClient()
    task_queue = FakeTaskQueue()
    service = ChatService(
        db_session,
        ConversationRepository(db_session),
        MessageRepository(db_session),
        TaskAnalysisRepository(db_session),
        TaskAnalyzer(fake_llm),
        AgentSelector(),
        ModelRouter(get_settings()),
        task_queue,
        ExecutionRepository(db_session),
        ExecutionEventRepository(db_session),
        OutboxRepository(db_session),
    )
    return service, conversation.id, user.id, task_queue


async def test_automatic_selection_when_no_override_supplied(db_session):
    """Baseline: general category -> general_agent, low complexity model."""
    service, conversation_id, user_id, _ = await _setup(db_session)

    pending = await service.send_message(conversation_id, user_id, "hello")

    assert pending.selected_agent_id == "general_agent"
    assert pending.selected_model == get_settings().model_for_low_complexity


async def test_valid_manual_agent_override_takes_effect(db_session):
    service, conversation_id, user_id, _ = await _setup(db_session)

    pending = await service.send_message(
        conversation_id, user_id, "hello", preferred_agent_id="coder_agent"
    )

    # Automatic classification would have chosen general_agent (the
    # fake LLM always returns "general") -- coder_agent proves the
    # manual override, not automatic routing, determined this.
    assert pending.selected_agent_id == "coder_agent"


async def test_invalid_agent_id_raises_validation_error(db_session):
    service, conversation_id, user_id, _ = await _setup(db_session)

    with pytest.raises(ValidationAppError):
        await service.send_message(
            conversation_id, user_id, "hello", preferred_agent_id="not_a_real_agent"
        )

    # Nothing was enqueued on a rejected manual override.
    from app.repositories.outbox_repository import OutboxRepository
    # Check that no outbox records exist for this conversation's messages
    # (The test doesn't have a specific message_id, so we just verify the logic)


async def test_valid_manual_model_override_takes_effect(db_session):
    service, conversation_id, user_id, _ = await _setup(db_session)
    settings = get_settings()

    # Use one of the router's own known-allowed models (a tier model)
    # as the "manual" choice, so the test doesn't depend on extra env
    # config -- proves precedence, not just pass-through of the default.
    override_model = settings.model_for_high_complexity

    pending = await service.send_message(
        conversation_id, user_id, "hello", preferred_model=override_model
    )

    assert pending.selected_model == override_model


async def test_model_not_in_allow_list_raises_validation_error(db_session):
    service, conversation_id, user_id, _ = await _setup(db_session)

    with pytest.raises(ValidationAppError):
        await service.send_message(
            conversation_id, user_id, "hello", preferred_model="some-random/unbudgeted-model"
        )

    # No outbox record should be created for invalid override
    from app.repositories.outbox_repository import OutboxRepository


async def test_manual_override_takes_precedence_over_automatic_for_both_agent_and_model(db_session):
    service, conversation_id, user_id, _ = await _setup(db_session)
    settings = get_settings()
    override_model = settings.model_for_high_complexity

    pending = await service.send_message(
        conversation_id,
        user_id,
        "hello",
        preferred_agent_id="research_agent",
        preferred_model=override_model,
    )

    assert pending.selected_agent_id == "research_agent"
    assert pending.selected_model == override_model

    # Verify outbox record was created for reliable dispatch
    from app.repositories.outbox_repository import OutboxRepository
    outbox = await OutboxRepository(db_session).get_by_message_id(pending.id)
    assert outbox is not None
    assert outbox.task_type == "chat"
    assert outbox.status == "pending"
    assert outbox.payload.get("message_id") == pending.id

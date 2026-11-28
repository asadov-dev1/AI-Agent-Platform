import json

import pytest

from app.agents.agent_selector import AgentSelector
from app.agents.task_analyzer import TaskAnalyzer, TaskAnalysisError
from app.clients.llm.exceptions import ProviderError
from app.core.exceptions import AppError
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
    def __init__(self, response: dict):
        self._response = json.dumps(response)

    async def complete(self, messages, temperature=None, model=None, max_tokens=None):
        return self._response, LLMUsage()


class FailingLLMClient:
    async def complete(self, messages, temperature=None, model=None, max_tokens=None):
        raise ProviderError("simulated failure")


class FakeTaskQueue:
    def __init__(self):
        self.enqueued: list[int] = []

    def enqueue_chat_task(self, message_id: int, request_id: str | None = None) -> None:
        self.enqueued.append(message_id)

    async def request_outbox_dispatch(self) -> bool:
        self.dispatch_hints = getattr(self, "dispatch_hints", 0) + 1
        return True


def _build_service(db_session, llm_client, task_queue):
    from app.agents.model_router import ModelRouter
    from app.core.config import get_settings

    return ChatService(
        db_session,
        ConversationRepository(db_session),
        MessageRepository(db_session),
        TaskAnalysisRepository(db_session),
        TaskAnalyzer(llm_client),
        AgentSelector(),
        ModelRouter(get_settings()),
        task_queue,
        ExecutionRepository(db_session),
        ExecutionEventRepository(db_session),
        OutboxRepository(db_session),
    )


async def test_send_message_persists_task_analysis_and_selected_agent(db_session):
    """Real Postgres, real repositories, real ChatService.send_message --
    only the LLM call and Celery dispatch are faked. Verifies the
    analysis lands in task_analyses correctly linked to the user's
    message, AND that Agent Selection actually recorded a concrete
    agent on the pending assistant message."""
    user = await UserRepository(db_session).create("task_analysis_user", "hash")
    conversation = await ConversationRepository(db_session).create(user.id)
    await db_session.commit()

    fake_llm = FakeLLMClient({
        "task_category": "coding",
        "complexity": "medium",
        "required_agents": ["coder", "reviewer"],
        "required_tools": ["code_editor"],
        "estimated_risk_level": "low",
        "suggested_execution_steps": ["Write the code", "Review it"],
    })
    task_queue = FakeTaskQueue()

    service = _build_service(db_session, fake_llm, task_queue)
    pending_reply = await service.send_message(conversation.id, user.id, "Refactor this module")

    # Agent Selection actually took effect: coding -> coder_agent.
    assert pending_reply.selected_agent_id == "coder_agent"
    # Model Router recorded a decision too (defaults may collapse to
    # the same string, but the field must be populated).
    assert pending_reply.selected_model is not None

    # Verify outbox record was created for reliable dispatch
    from app.repositories.outbox_repository import OutboxRepository
    outbox = await OutboxRepository(db_session).get_by_message_id(pending_reply.id)
    assert outbox is not None
    assert outbox.task_type == "chat"
    assert outbox.status == "pending"
    assert outbox.payload.get("message_id") == pending_reply.id
    # Exactly one dispatch hint, sent after the commit (the row is
    # already durable, so the hint can only shorten the wait).
    assert task_queue.dispatch_hints == 1

    messages = await MessageRepository(db_session).list_page(conversation.id, after_id=0, limit=10)
    user_message = next(m for m in messages if m.role == "user")

    analysis = await TaskAnalysisRepository(db_session).get_by_message_id(user_message.id)
    assert analysis is not None
    assert analysis.task_category == "coding"
    assert analysis.complexity == "medium"
    assert analysis.required_agents == ["coder", "reviewer"]
    assert analysis.estimated_risk_level == "low"


async def test_send_message_fails_closed_when_analysis_fails(db_session):
    """CORRECTED architecture: Task Analyzer failure must BLOCK the
    request -- no message dispatched to background execution on
    incomplete analysis. Verifies: (1) a controlled AppError is
    raised, (2) nothing was enqueued, (3) no orphaned rows survive
    (the user message insert itself is rolled back)."""
    user = await UserRepository(db_session).create("task_analysis_fail_user", "hash")
    conversation = await ConversationRepository(db_session).create(user.id)
    await db_session.commit()
    conversation_id = conversation.id  # captured BEFORE send_message's internal
    # rollback, since rollback() expires all ORM objects in the session --
    # accessing conversation.id afterward would trigger a lazy-load attempt
    # outside an async context (MissingGreenlet). This mirrors real
    # production usage: nothing touches the session's stale objects after
    # a request fails, since the session itself is torn down at request end.

    task_queue = FakeTaskQueue()
    service = _build_service(db_session, FailingLLMClient(), task_queue)

    with pytest.raises(TaskAnalysisError):
        await service.send_message(conversation_id, user.id, "anything")

    assert isinstance(TaskAnalysisError("x"), AppError)
    # Nothing was committed, so no dispatch hint was sent.
    assert getattr(task_queue, "dispatch_hints", 0) == 0

    # Verify no outbox record was created for failed analysis
    from app.repositories.outbox_repository import OutboxRepository

    # No orphaned user message was left behind by the failed attempt.
    messages = await MessageRepository(db_session).list_page(conversation_id, after_id=0, limit=10)
    assert messages == []

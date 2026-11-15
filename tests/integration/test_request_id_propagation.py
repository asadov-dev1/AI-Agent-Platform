import asyncio
from unittest.mock import patch

import pytest

from app.core.logging import request_id_var
from app.domain.conversations.models import Execution, MessageRole, MessageStatus
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository
from app.workers import tasks as tasks_module
from app.clients.llm.base import LLMUsage

pytestmark = pytest.mark.asyncio


async def test_request_id_is_set_in_logging_context_during_task_execution(
    independent_session, approving_reviewer
):
    """Proves the request_id passed to process_chat_message is
    actually visible via request_id_var (what the JSON logger reads)
    while the task's async work runs -- not just accepted as an
    unused parameter."""
    users = UserRepository(independent_session)
    user = await users.create("request_id_test_user", "hash")
    conversations = ConversationRepository(independent_session)
    conversation = await conversations.create(user.id)
    messages = MessageRepository(independent_session)

    pending = await messages.add(
        conversation.id, MessageRole.assistant.value, "", MessageStatus.pending.value
    )
    await independent_session.commit()

    # Create execution record and initial event (as ChatService would)
    exec_repo = ExecutionRepository(independent_session)
    event_repo = ExecutionEventRepository(independent_session)
    await exec_repo.create(
        execution_id=pending.id,
        conversation_id=conversation.id,
        user_id=user.id,
        status="pending",
    )
    await event_repo.add(
        execution_id=pending.id,
        sequence=1,
        event_type="execution_queued",
        payload={"execution_id": pending.id, "conversation_id": conversation.id},
    )
    await independent_session.commit()

    observed_request_id = {}

    async def capturing_respond_with_tools(self, history, tool_registry, model=None, on_tool_call=None):
        # Captured from INSIDE the async execution path, proving the
        # contextvar set in the sync Celery task body before
        # asyncio.run() was correctly inherited by this coroutine.
        observed_request_id["value"] = request_id_var.get()
        return "reply", LLMUsage()

    with patch.object(
        tasks_module.BaseAgent, "respond_with_tools", new=capturing_respond_with_tools
    ):
        # Run the REAL sync Celery entrypoint (not just the inner async
        # function) in a separate thread: it internally calls
        # asyncio.run(), which cannot run inside this test's own
        # already-running event loop (pytest-asyncio artifact, not a
        # production concern -- Celery always calls this from a plain
        # synchronous worker thread with no enclosing loop, exactly
        # what asyncio.to_thread gives us here).
        await asyncio.to_thread(
            lambda: tasks_module.process_chat_message.apply(
                args=[pending.id], kwargs={"request_id": "req-abc-123"}
            ).get()
        )

    assert observed_request_id["value"] == "req-abc-123"
    # Contextvar must be reset after the task -- must not leak into
    # whatever the worker process does next.
    assert request_id_var.get() == "-"

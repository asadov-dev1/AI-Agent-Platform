"""Real-PostgreSQL regression tests for the outbox dispatch path.

Unlike the fake-session unit tests, these use the worker's own
``new_worker_session_context`` (a separate connection, exactly like a
Celery task) so they prove that a *committed* outbox row is visible to
the poller and that its status transitions survive a real transaction.

They create and delete only their own user (cascading to its
conversations/messages/executions/outbox rows), so they are safe to run
against the disposable test database.
"""
from uuid import uuid4

from sqlalchemy import delete

from app.database.session import new_worker_session_context
from app.domain.conversations.models import Message, Outbox
from app.domain.users.models import User
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.user_repository import UserRepository
from app.workers import tasks as tasks_module
from app.clients.llm.base import LLMUsage


async def _delete_user(user_id: int) -> None:
    async with new_worker_session_context() as session:
        await session.execute(delete(User).where(User.id == user_id))
        await session.commit()


async def _seed_chat_outbox(payload: dict | None = None):
    async with new_worker_session_context() as session:
        user = await UserRepository(session).create(
            f"outbox_{uuid4().hex}", "not-a-real-password-hash"
        )
        conversation = await ConversationRepository(session).create(user.id)
        message = await MessageRepository(session).add(
            conversation.id, "assistant", "", "pending"
        )
        outbox = await OutboxRepository(session).add(
            task_type="chat",
            message_id=message.id,
            payload=payload or {"message_id": message.id, "request_id": "req-test"},
        )
        await session.commit()
        return user.id, conversation.id, message.id, outbox.outbox_id


async def _get_outbox(outbox_id: int) -> Outbox:
    async with new_worker_session_context() as session:
        return await session.get(Outbox, outbox_id)


async def test_committed_outbox_is_dispatched_and_marked_delivered(monkeypatch):
    calls = []
    monkeypatch.setattr(
        tasks_module.celery_app,
        "send_task",
        lambda name, args: calls.append((name, args)),
    )
    user_id, _, message_id, outbox_id = await _seed_chat_outbox()

    try:
        await tasks_module._process_outbox_async(limit=100)

        expected = ("app.workers.tasks.process_chat_message", [message_id, "req-test"])
        assert expected in calls

        outbox = await _get_outbox(outbox_id)
        assert outbox.status == "delivered"
        assert outbox.attempts == 1
        assert outbox.last_error is None
        assert outbox.delivered_at is not None

        # A second poll must not publish an already-delivered row again.
        calls.clear()
        await tasks_module._process_outbox_async(limit=100)
        assert expected not in calls
    finally:
        await _delete_user(user_id)


async def test_broker_failure_returns_row_to_pending_then_retry_delivers(monkeypatch):
    def failing_send_task(name, args):
        raise RuntimeError("broker unreachable")

    monkeypatch.setattr(tasks_module.celery_app, "send_task", failing_send_task)
    user_id, _, message_id, outbox_id = await _seed_chat_outbox()

    try:
        await tasks_module._process_outbox_async(limit=100)

        outbox = await _get_outbox(outbox_id)
        assert outbox.status == "pending"
        assert outbox.attempts == 1
        assert outbox.last_error is not None
        assert "RuntimeError: broker unreachable" in outbox.last_error

        calls = []
        monkeypatch.setattr(
            tasks_module.celery_app,
            "send_task",
            lambda name, args: calls.append((name, args)),
        )

        await tasks_module._process_outbox_async(limit=100)

        assert (
            "app.workers.tasks.process_chat_message",
            [message_id, "req-test"],
        ) in calls
        outbox = await _get_outbox(outbox_id)
        assert outbox.status == "delivered"
        assert outbox.attempts == 2
        assert outbox.last_error is None
    finally:
        await _delete_user(user_id)


async def test_invalid_payload_is_terminal_and_fails_the_chat_target(monkeypatch):
    calls = []
    monkeypatch.setattr(
        tasks_module.celery_app,
        "send_task",
        lambda name, args: calls.append((name, args)),
    )
    user_id, conversation_id, message_id, outbox_id = await _seed_chat_outbox(
        payload={"message_id": 999_999_999}
    )

    async with new_worker_session_context() as session:
        await ExecutionRepository(session).create(
            execution_id=message_id,
            conversation_id=conversation_id,
            user_id=user_id,
            status="pending",
        )
        await ExecutionEventRepository(session).add(
            execution_id=message_id,
            sequence=1,
            event_type="execution_queued",
            payload={"execution_id": message_id},
        )
        await session.commit()

    try:
        await tasks_module._process_outbox_async(limit=100)

        assert calls == []

        outbox = await _get_outbox(outbox_id)
        assert outbox.status == "failed"
        assert outbox.attempts == 1
        assert "does not match" in outbox.last_error

        async with new_worker_session_context() as session:
            message = await session.get(Message, message_id)
            assert message.status == "failed"
            assert message.error == tasks_module._OUTBOX_TERMINAL_ERROR

            execution = await ExecutionRepository(session).get_by_id(message_id)
            assert execution.status == "failed"

            events = await ExecutionEventRepository(session).get_all_events(message_id)
            terminal = [event for event in events if event.event_type == "execution_failed"]
            assert len(terminal) == 1
            assert terminal[0].sequence == 3
    finally:
        await _delete_user(user_id)


async def test_duplicate_worker_delivery_completes_message_once(monkeypatch, approving_reviewer):
    async with new_worker_session_context() as session:
        user = await UserRepository(session).create(
            f"outbox_{uuid4().hex}", "not-a-real-password-hash"
        )
        conversation = await ConversationRepository(session).create(user.id)
        pending = await MessageRepository(session).add(
            conversation.id, "assistant", "", "pending"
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
        user_id, message_id = user.id, pending.id

    async def fake_respond_with_tools(self, history, tool_registry, model=None, on_tool_call=None):
        return "the only reply", LLMUsage()

    monkeypatch.setattr(
        tasks_module.BaseAgent, "respond_with_tools", fake_respond_with_tools
    )

    try:
        await tasks_module._process_chat_message_async(message_id)
        await tasks_module._process_chat_message_async(message_id)

        async with new_worker_session_context() as session:
            message = await session.get(Message, message_id)
            assert message.status == "completed"
            assert message.content == "the only reply"

            events = await ExecutionEventRepository(session).get_all_events(message_id)
            completed = [event for event in events if event.event_type == "execution_completed"]
            assert len(completed) == 1
    finally:
        await _delete_user(user_id)

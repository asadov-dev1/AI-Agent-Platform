"""Builders shared by the execution history / live progress tests.

They write through the real repositories and COMMIT, so the rows are
visible to code that opens its own session (the worker, the SSE route).
Use them with the ``independent_session`` / ``independent_session_client``
fixtures, which truncate afterwards.
"""
from app.domain.conversations.models import MessageRole, MessageStatus
from app.domain.users.models import User
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository


async def create_user(session, username: str) -> User:
    user = await UserRepository(session).create(username, "hash")
    await session.commit()
    return user


async def create_conversation(session, user: User) -> int:
    conversation = await ConversationRepository(session).create(user.id)
    await session.commit()
    return conversation.id


async def create_pending_execution(
    session, user: User, conversation_id: int, *, agent_id: str | None = "general_agent"
) -> int:
    """A user message, its pending assistant reply, the execution row and
    the two events ChatService writes -- i.e. the state right after a
    message was sent and before a worker picked it up. Returns the
    execution id (== the assistant message id)."""
    messages = MessageRepository(session)
    await messages.add(
        conversation_id, MessageRole.user.value, "hi", MessageStatus.completed.value
    )
    pending = await messages.add(
        conversation_id,
        MessageRole.assistant.value,
        "",
        MessageStatus.pending.value,
        selected_agent_id=agent_id,
        selected_model="deepseek/deepseek-chat",
    )
    await ExecutionRepository(session).create(
        execution_id=pending.id,
        conversation_id=conversation_id,
        user_id=user.id,
        status="pending",
        selected_agent_id=agent_id,
        selected_model="deepseek/deepseek-chat",
    )
    events = ExecutionEventRepository(session)
    await events.append(pending.id, "execution_queued", {"execution_id": pending.id})
    await events.append(
        pending.id,
        "agent_selected",
        {"execution_id": pending.id, "role": "primary", "agent_id": agent_id},
    )
    await session.commit()
    return pending.id


async def append_event(session, execution_id: int, event_type: str, payload: dict | None = None) -> int:
    sequence = await ExecutionEventRepository(session).append(
        execution_id, event_type, {"execution_id": execution_id, **(payload or {})}
    )
    await session.commit()
    return sequence


async def finish_execution(session, execution_id: int, reply: str = "done") -> None:
    """Completes the message and the execution in one transaction, with
    the terminal events, exactly as the worker's success path does."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    executions = ExecutionRepository(session)
    await executions.claim_running(execution_id, now)
    await MessageRepository(session).complete_pending(execution_id, reply)
    await executions.complete_execution(execution_id, now)
    events = ExecutionEventRepository(session)
    await events.append(
        execution_id,
        "execution_completed",
        {"execution_id": execution_id, "final_status": "completed"},
    )
    await session.commit()

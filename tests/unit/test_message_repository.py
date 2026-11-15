import pytest

from app.domain.conversations.models import MessageRole, MessageStatus
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository

pytestmark = pytest.mark.asyncio


async def _make_user_and_conversation(db_session):
    users = UserRepository(db_session)
    user = await users.create("alice", "hashed")
    conversations = ConversationRepository(db_session)
    conversation = await conversations.create(user.id, title="test")
    await db_session.commit()
    return user, conversation


async def test_keyset_pagination_returns_only_after_id(db_session):
    user, conversation = await _make_user_and_conversation(db_session)
    messages_repo = MessageRepository(db_session)

    for i in range(5):
        await messages_repo.add(conversation.id, MessageRole.user.value, f"msg-{i}", MessageStatus.completed.value)
    await db_session.commit()

    first_page = await messages_repo.list_page(conversation.id, after_id=0, limit=2)
    assert len(first_page) == 2
    assert [m.content for m in first_page] == ["msg-0", "msg-1"]

    second_page = await messages_repo.list_page(conversation.id, after_id=first_page[-1].id, limit=2)
    assert [m.content for m in second_page] == ["msg-2", "msg-3"]


async def test_complete_pending_transitions_only_once(db_session):
    user, conversation = await _make_user_and_conversation(db_session)
    messages_repo = MessageRepository(db_session)

    pending = await messages_repo.add(
        conversation.id, MessageRole.assistant.value, "", MessageStatus.pending.value
    )
    await db_session.commit()

    first_result = await messages_repo.complete_pending(pending.id, "final answer")
    await db_session.commit()
    assert first_result is True

    # Simulates a retried/redelivered Celery task hitting the same message.
    second_result = await messages_repo.complete_pending(pending.id, "a duplicate answer")
    await db_session.commit()
    assert second_result is False

    reloaded = await messages_repo.get_by_id(pending.id)
    assert reloaded.content == "final answer"  # not overwritten by the second call


async def test_fail_pending_does_not_override_completed(db_session):
    user, conversation = await _make_user_and_conversation(db_session)
    messages_repo = MessageRepository(db_session)

    pending = await messages_repo.add(
        conversation.id, MessageRole.assistant.value, "", MessageStatus.pending.value
    )
    await db_session.commit()

    await messages_repo.complete_pending(pending.id, "already done")
    await db_session.commit()

    result = await messages_repo.fail_pending(pending.id, "late failure")
    await db_session.commit()

    assert result is False
    reloaded = await messages_repo.get_by_id(pending.id)
    assert reloaded.status == MessageStatus.completed.value

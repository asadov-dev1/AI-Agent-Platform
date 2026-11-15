"""The SSE route must cap concurrently open streams per user. Like
test_realtime.py, this calls the route function directly rather than going
through httpx.ASGITransport, which cannot drive a long-lived EventSource
response (see the explanation in test_realtime.py)."""
import pytest

from app.api.routes.realtime import stream_messages
from app.core.config import get_settings
from app.core.exceptions import RateLimitExceededError
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.user_repository import UserRepository

pytestmark = pytest.mark.asyncio


class _Request:
    """Minimal Request stand-in. `disconnected` flips is_disconnected()."""

    def __init__(self, disconnected: bool = False):
        self.disconnected = disconnected

    async def is_disconnected(self) -> bool:
        return self.disconnected


async def _user_with_conversation(independent_session, username: str):
    user = await UserRepository(independent_session).create(username, "hash")
    conversation = await ConversationRepository(independent_session).create(user.id, title="t")
    await independent_session.commit()
    return user, conversation.id


async def test_a_user_cannot_open_more_streams_than_the_cap(independent_session):
    cap = get_settings().max_concurrent_streams_per_user
    user, conversation_id = await _user_with_conversation(independent_session, "sse_cap_user")

    for _ in range(cap):
        await stream_messages(conversation_id, _Request(), user)  # slot is claimed on open

    with pytest.raises(RateLimitExceededError) as exc_info:
        await stream_messages(conversation_id, _Request(), user)

    assert exc_info.value.status_code == 429
    assert exc_info.value.retry_after_seconds > 0


async def test_the_cap_is_per_user_not_global(independent_session):
    cap = get_settings().max_concurrent_streams_per_user
    heavy, heavy_conversation = await _user_with_conversation(independent_session, "sse_heavy")
    other, other_conversation = await _user_with_conversation(independent_session, "sse_other")
    for _ in range(cap):
        await stream_messages(heavy_conversation, _Request(), heavy)

    response = await stream_messages(other_conversation, _Request(), other)

    assert response is not None


async def test_a_finished_stream_releases_its_slot(independent_session):
    cap = get_settings().max_concurrent_streams_per_user
    user, conversation_id = await _user_with_conversation(independent_session, "sse_release_user")
    for _ in range(cap - 1):
        await stream_messages(conversation_id, _Request(), user)

    # This one ends immediately (client already gone). Draining it runs the
    # generator's `finally`, which must give the slot back.
    closing = await stream_messages(conversation_id, _Request(disconnected=True), user)
    async for _ in closing.body_iterator:
        pass

    # cap-1 streams are still held open and the closed one was released, so
    # exactly one slot is free; taking it succeeds, and the next one is refused.
    await stream_messages(conversation_id, _Request(), user)
    with pytest.raises(RateLimitExceededError):
        await stream_messages(conversation_id, _Request(), user)


async def test_the_limit_does_not_apply_before_ownership_is_established(independent_session):
    """An unowned conversation is still a plain 404 and must not consume a slot."""
    from app.core.exceptions import NotFoundError

    cap = get_settings().max_concurrent_streams_per_user
    user, conversation_id = await _user_with_conversation(independent_session, "sse_owner_user")

    for _ in range(cap + 3):
        with pytest.raises(NotFoundError):
            await stream_messages(conversation_id + 1000, _Request(), user)

    await stream_messages(conversation_id, _Request(), user)  # no slots were consumed

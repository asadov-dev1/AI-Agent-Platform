"""The worker must never load a conversation's whole history into memory,
and bounding the query must not change what the model is shown."""
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from app.agents.context_manager import truncate_history_to_token_budget
from app.domain.conversations.models import MessageStatus
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository
from app.workers import tasks

pytestmark = pytest.mark.asyncio

CHARS_PER_TOKEN = 4


async def _conversation_with_messages(db_session, username: str, contents: list[str], status="completed"):
    user = await UserRepository(db_session).create(username, "hash")
    conversation = await ConversationRepository(db_session).create(user.id, title="t")
    repo = MessageRepository(db_session)
    ids = [
        (await repo.add(conversation.id, "user" if i % 2 == 0 else "assistant", text, status)).id
        for i, text in enumerate(contents)
    ]
    await db_session.commit()
    return conversation.id, ids


def _settings(max_tokens: int):
    return SimpleNamespace(max_context_tokens=max_tokens, chars_per_token_estimate=CHARS_PER_TOKEN)


async def test_recent_completed_returns_newest_n_in_chronological_order(db_session):
    conversation_id, ids = await _conversation_with_messages(
        db_session, "hist_order", [f"m{i}" for i in range(8)]
    )

    rows = await MessageRepository(db_session).list_recent_completed(conversation_id, limit=3)

    assert [m.id for m in rows] == ids[-3:]


async def test_recent_completed_ignores_pending_and_failed_messages(db_session):
    conversation_id, ids = await _conversation_with_messages(db_session, "hist_status", ["a", "b", "c"])
    repo = MessageRepository(db_session)
    await repo.add(conversation_id, "assistant", "", MessageStatus.pending.value)
    await repo.add(conversation_id, "assistant", "x", MessageStatus.failed.value)
    await db_session.commit()

    rows = await repo.list_recent_completed(conversation_id, limit=10)

    assert [m.id for m in rows] == ids


async def test_loader_caps_rows_in_sql_at_the_token_budget_plus_one(db_session, monkeypatch):
    conversation_id, _ = await _conversation_with_messages(
        db_session, "hist_limit", [f"message {i}" for i in range(40)]
    )
    monkeypatch.setattr(tasks, "get_settings", lambda: _settings(max_tokens=5))
    captured: list[tuple[str, tuple]] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        if "FROM messages" in statement:
            captured.append((statement, parameters))

    engine = db_session.bind.sync_engine
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        history = await tasks._load_conversation_history(db_session, conversation_id)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert len(captured) == 1
    statement, parameters = captured[0]
    assert "LIMIT" in statement.upper()
    assert 6 in parameters  # max_context_tokens (5) + 1
    assert len(history) <= 5


@pytest.mark.parametrize("max_tokens", [3, 10, 50, 1000])
async def test_bounding_the_query_gives_the_same_history_as_loading_everything(
    db_session, monkeypatch, max_tokens
):
    """Equivalence: what the model sees is identical to the old
    load-everything-then-truncate behavior, for short and long messages."""
    contents = [("word " * (i % 9)) or "x" for i in range(60)]  # 0..8 words, some empty -> 'x'
    conversation_id, _ = await _conversation_with_messages(
        db_session, f"hist_equiv_{max_tokens}", contents
    )
    monkeypatch.setattr(tasks, "get_settings", lambda: _settings(max_tokens))

    everything = [
        {"role": m.role, "content": m.content}
        for m in await MessageRepository(db_session).list_recent_completed(conversation_id, limit=10_000)
    ]
    expected = truncate_history_to_token_budget(everything, max_tokens, CHARS_PER_TOKEN)

    assert await tasks._load_conversation_history(db_session, conversation_id) == expected


async def test_an_oversized_latest_message_is_still_kept(db_session, monkeypatch):
    """truncate keeps the most recent message even if it alone exceeds the
    budget; the bounded query must not lose that guarantee."""
    conversation_id, _ = await _conversation_with_messages(
        db_session, "hist_big_last", ["short", "x" * 1000]
    )
    monkeypatch.setattr(tasks, "get_settings", lambda: _settings(max_tokens=2))

    history = await tasks._load_conversation_history(db_session, conversation_id)

    assert history == [{"role": "assistant", "content": "x" * 1000}]

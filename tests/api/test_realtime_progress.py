"""Live execution progress over the SSE stream, and resume without loss.

Like tests/api/test_realtime.py, these drive the route function's real
generator directly (httpx's ASGITransport cannot consume a long-lived
EventSourceResponse); only the HTTP transport is bypassed. Requests that
are rejected before streaming starts do go through HTTP.
"""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

import app.api.routes.realtime as realtime
from app.api.routes.realtime import (
    format_stream_cursor,
    parse_stream_cursor,
    stream_messages,
)
from app.core.exceptions import NotFoundError, ValidationAppError
from app.database.session import get_session_factory
from tests.execution_fixtures import (
    append_event,
    create_conversation,
    create_pending_execution,
    create_user,
    finish_execution,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _fast_polling(monkeypatch):
    monkeypatch.setattr(realtime, "POLL_INTERVAL_SECONDS", 0.02)


def _request() -> AsyncMock:
    request = AsyncMock()
    request.is_disconnected = AsyncMock(return_value=False)
    return request


async def _read(response, until, timeout: float = 10.0) -> list[dict]:
    """Consumes the stream until ``until(frames)`` is true, then closes it
    (which releases the per-user stream slot, as a disconnect does)."""
    frames: list[dict] = []
    iterator = response.body_iterator
    try:
        async with asyncio.timeout(timeout):
            async for frame in iterator:
                frames.append(frame)
                if until(frames):
                    break
    finally:
        await iterator.aclose()
    return frames


async def _read_all(monkeypatch, response) -> list[dict]:
    """Reads a short-lived stream to its natural end: everything the
    server has to send for the current database state."""
    monkeypatch.setattr(realtime, "MAX_STREAM_SECONDS", 0.2)
    return await _read(response, lambda frames: frames[-1]["event"] == "stream_end")


def _progress(frames: list[dict]) -> list[tuple[int, int, str]]:
    """(execution_id, sequence, event_type) of every durable execution
    event in the frames -- those are the ones that carry an id."""
    out = []
    for frame in frames:
        if frame["event"] in ("stream_ready", "stream_end") or "id" not in frame:
            continue
        data = json.loads(frame["data"])
        out.append((data["execution_id"], data["sequence"], data["event_type"]))
    return out


def _last_id(frames: list[dict]) -> str:
    """The resume position a client holds after receiving ``frames``."""
    return [f["id"] for f in frames if "id" in f][-1]


async def _open_execution(session, username: str):
    user = await create_user(session, username)
    conversation_id = await create_conversation(session, user)
    execution_id = await create_pending_execution(session, user, conversation_id)
    return user, conversation_id, execution_id


# --------------------------------------------------------------------------
# Live delivery
# --------------------------------------------------------------------------


async def test_progress_events_are_pushed_live_in_order_with_resume_ids(independent_session):
    user, conv_id, exec_id = await _open_execution(independent_session, "live_user")
    factory = get_session_factory()

    async def worker():
        async with factory() as session:
            await asyncio.sleep(0.1)
            await append_event(session, exec_id, "execution_started", {"agent_id": "general_agent"})
            await asyncio.sleep(0.1)
            await append_event(session, exec_id, "tool_started", {"tool_id": "calculator"})
            await append_event(session, exec_id, "tool_completed", {"tool_id": "calculator", "result": "42"})
            await asyncio.sleep(0.1)
            await finish_execution(session, exec_id, "the answer")

    task = asyncio.create_task(worker())
    response = await stream_messages(conv_id, _request(), user)
    frames = await _read(
        response,
        lambda fs: any(f["event"] == "execution_completed" for f in fs)
        and any(
            f["event"] == "message_update"
            and json.loads(f["data"]).get("id") == exec_id
            and json.loads(f["data"]).get("status") == "completed"
            for f in fs
        ),
    )
    await task

    assert frames[0]["event"] == "stream_ready"
    assert _progress(frames) == [
        (exec_id, 1, "execution_queued"),
        (exec_id, 2, "agent_selected"),
        (exec_id, 3, "execution_started"),
        (exec_id, 4, "tool_started"),
        (exec_id, 5, "tool_completed"),
        (exec_id, 6, "execution_completed"),
    ]
    # Each durable event's id is the stream's resume position after it.
    ids = [f["id"] for f in frames if f["event"] not in ("stream_ready",) and "id" in f]
    assert ids == [f"{exec_id}:{n}" for n in range(1, 7)]
    # The SSE event name is the event type, and the data is timestamped.
    tool = next(f for f in frames if f["event"] == "tool_completed")
    data = json.loads(tool["data"])
    assert data["result"] == "42" and data["created_at"]
    # The assistant reply still arrives as a message_update.
    replies = [
        json.loads(f["data"])
        for f in frames
        if f["event"] == "message_update" and json.loads(f["data"]).get("id") == exec_id
    ]
    assert replies[-1]["status"] == "completed" and replies[-1]["content"] == "the answer"


async def test_execution_started_after_the_stream_opened_is_followed(independent_session):
    user = await create_user(independent_session, "late_execution_user")
    conv_id = await create_conversation(independent_session, user)
    factory = get_session_factory()
    created: dict[str, int] = {}

    async def send_later():
        await asyncio.sleep(0.1)
        async with factory() as session:
            created["id"] = await create_pending_execution(session, user, conv_id)

    task = asyncio.create_task(send_later())
    response = await stream_messages(conv_id, _request(), user)
    frames = await _read(response, lambda fs: len(_progress(fs)) >= 2)
    await task

    assert frames[0]["id"] == "0:0"  # nothing to resume from yet
    assert _progress(frames) == [
        (created["id"], 1, "execution_queued"),
        (created["id"], 2, "agent_selected"),
    ]


async def test_a_backlog_larger_than_one_poll_batch_is_delivered_completely(
    independent_session, monkeypatch
):
    user, conv_id, exec_id = await _open_execution(independent_session, "backlog_user")
    for index in range(9):
        await append_event(independent_session, exec_id, "tool_started", {"call_index": index})
    await finish_execution(independent_session, exec_id)
    monkeypatch.setattr(realtime, "EVENT_BATCH_SIZE", 3)

    # Resume from the very beginning of this conversation.
    response = await stream_messages(conv_id, _request(), user, cursor="0:0")
    frames = await _read_all(monkeypatch, response)

    assert [seq for _, seq, _ in _progress(frames)] == list(range(1, 13))


# --------------------------------------------------------------------------
# Reconnect / replay
# --------------------------------------------------------------------------


async def test_reconnect_with_the_last_id_delivers_exactly_the_unseen_events(
    independent_session, monkeypatch
):
    user, conv_id, exec_a = await _open_execution(independent_session, "resume_user")
    await append_event(independent_session, exec_a, "execution_started")

    # First connection: sees A's first three events, then drops.
    response = await stream_messages(conv_id, _request(), user)
    first = await _read(response, lambda fs: len(_progress(fs)) == 3)
    assert _progress(first) == [
        (exec_a, 1, "execution_queued"),
        (exec_a, 2, "agent_selected"),
        (exec_a, 3, "execution_started"),
    ]
    last_id = _last_id(first)

    # While disconnected: A makes progress and finishes; B is created,
    # runs and finishes entirely; C is created and is still running.
    await append_event(independent_session, exec_a, "tool_started", {"tool_id": "calculator"})
    await append_event(independent_session, exec_a, "tool_completed", {"tool_id": "calculator"})
    await finish_execution(independent_session, exec_a)
    exec_b = await create_pending_execution(independent_session, user, conv_id)
    await append_event(independent_session, exec_b, "execution_started")
    await finish_execution(independent_session, exec_b)
    exec_c = await create_pending_execution(independent_session, user, conv_id)

    response = await stream_messages(conv_id, _request(), user, cursor=last_id)
    second = await _read_all(monkeypatch, response)

    assert _progress(second) == [
        (exec_a, 4, "tool_started"),
        (exec_a, 5, "tool_completed"),
        (exec_a, 6, "execution_completed"),
        (exec_b, 1, "execution_queued"),
        (exec_b, 2, "agent_selected"),
        (exec_b, 3, "execution_started"),
        (exec_b, 4, "execution_completed"),
        (exec_c, 1, "execution_queued"),
        (exec_c, 2, "agent_selected"),
    ]

    # Resuming again from the end of that connection repeats nothing.
    response = await stream_messages(conv_id, _request(), user, cursor=_last_id(second))
    third = await _read_all(monkeypatch, response)
    assert _progress(third) == []

    # ...and picks up exactly what C does next.
    await append_event(independent_session, exec_c, "execution_started")
    response = await stream_messages(conv_id, _request(), user, cursor=_last_id(second))
    fourth = await _read_all(monkeypatch, response)
    assert _progress(fourth) == [(exec_c, 3, "execution_started")]


async def test_last_event_id_header_resumes_like_the_cursor_parameter(
    independent_session, monkeypatch
):
    user, conv_id, exec_id = await _open_execution(independent_session, "header_user")
    await append_event(independent_session, exec_id, "execution_started")

    response = await stream_messages(
        conv_id, _request(), user, last_event_id=f"{exec_id}:2"
    )
    frames = await _read_all(monkeypatch, response)
    assert _progress(frames) == [(exec_id, 3, "execution_started")]


async def test_stream_ready_id_resumes_events_missed_before_any_progress_was_seen(
    independent_session, monkeypatch
):
    """The client connected, got only stream_ready, and dropped. An
    execution that ran to completion in the gap must not be lost."""
    user = await create_user(independent_session, "ready_user")
    conv_id = await create_conversation(independent_session, user)

    response = await stream_messages(conv_id, _request(), user)
    ready = (await _read(response, lambda fs: True))[0]
    assert ready["event"] == "stream_ready"
    assert json.loads(ready["data"])["cursor"] == ready["id"]

    exec_id = await create_pending_execution(independent_session, user, conv_id)
    await finish_execution(independent_session, exec_id)

    response = await stream_messages(conv_id, _request(), user, cursor=ready["id"])
    frames = await _read_all(monkeypatch, response)
    assert [seq for _, seq, _ in _progress(frames)] == [1, 2, 3]


async def test_fresh_connection_does_not_replay_finished_executions(
    independent_session, monkeypatch
):
    user, conv_id, done = await _open_execution(independent_session, "fresh_user")
    await finish_execution(independent_session, done)
    running = await create_pending_execution(independent_session, user, conv_id)

    response = await stream_messages(conv_id, _request(), user)
    frames = await _read_all(monkeypatch, response)

    # History belongs to the executions API; the stream follows live work.
    assert _progress(frames) == [
        (running, 1, "execution_queued"),
        (running, 2, "agent_selected"),
    ]


async def test_legacy_execution_id_and_sequence_parameters_still_replay(
    independent_session, monkeypatch
):
    user, conv_id, exec_id = await _open_execution(independent_session, "legacy_user")
    await finish_execution(independent_session, exec_id)

    response = await stream_messages(
        conv_id, _request(), user, execution_id=exec_id, sequence=1
    )
    frames = await _read_all(monkeypatch, response)
    assert _progress(frames) == [
        (exec_id, 2, "agent_selected"),
        (exec_id, 3, "execution_completed"),
    ]


# --------------------------------------------------------------------------
# Ownership and sanitization on the stream
# --------------------------------------------------------------------------


async def test_cursor_cannot_pull_another_users_execution_into_the_stream(
    independent_session, monkeypatch
):
    owner, owner_conv, owner_exec = await _open_execution(independent_session, "stream_owner")
    await append_event(independent_session, owner_exec, "tool_completed", {"result": "private"})
    intruder = await create_user(independent_session, "stream_intruder")
    intruder_conv = await create_conversation(independent_session, intruder)

    # The intruder names the owner's execution in their own conversation's
    # stream cursor, with and without their own baseline.
    for cursor in (f"{owner_exec}:0", f"0:0,{owner_exec}:0"):
        response = await stream_messages(intruder_conv, _request(), intruder, cursor=cursor)
        frames = await _read_all(monkeypatch, response)
        assert _progress(frames) == []
        assert "private" not in json.dumps(frames)

    # The explicit legacy parameter is a 404, same as a missing execution.
    with pytest.raises(NotFoundError):
        await stream_messages(
            intruder_conv, _request(), intruder, execution_id=owner_exec, sequence=0
        )
    with pytest.raises(NotFoundError):
        await stream_messages(
            intruder_conv, _request(), intruder, execution_id=999_999, sequence=0
        )
    # And the owner's conversation itself stays closed to the intruder.
    with pytest.raises(NotFoundError):
        await stream_messages(owner_conv, _request(), intruder)


async def test_own_execution_from_another_conversation_is_not_streamed(
    independent_session, monkeypatch
):
    user, _conv_a, exec_a = await _open_execution(independent_session, "two_conv_user")
    conv_b = await create_conversation(independent_session, user)

    response = await stream_messages(conv_b, _request(), user, cursor=f"{exec_a}:0")
    frames = await _read_all(monkeypatch, response)
    assert _progress(frames) == []


async def test_streamed_payloads_are_sanitized_even_for_legacy_rows(
    independent_session, monkeypatch
):
    from sqlalchemy import text

    user, conv_id, exec_id = await _open_execution(independent_session, "stream_redact_user")
    leaked = "sk-or-v1-0123456789abcdef0123456789abcdef"
    await independent_session.execute(
        text(
            "INSERT INTO execution_events (execution_id, sequence, event_type, payload) "
            "VALUES (:e, 3, 'tool_completed', CAST(:p AS jsonb))"
        ),
        {"e": exec_id, "p": json.dumps({"arguments": {"token": leaked}, "result": leaked})},
    )
    await independent_session.execute(
        text("UPDATE messages SET status = 'failed', error = :err WHERE id = :id"),
        {"err": f"provider said Authorization: Bearer {leaked}", "id": exec_id},
    )
    await independent_session.commit()

    response = await stream_messages(conv_id, _request(), user)
    frames = await _read_all(monkeypatch, response)

    assert (exec_id, 3, "tool_completed") in _progress(frames)
    assert leaked not in json.dumps(frames)


# --------------------------------------------------------------------------
# Cursor format
# --------------------------------------------------------------------------


def test_cursor_round_trips():
    assert parse_stream_cursor("0:0") == {0: 0}
    assert parse_stream_cursor("12:5,13:9") == {12: 5, 13: 9}
    assert parse_stream_cursor(" 12:5 , 12:7 ") == {12: 7}
    assert format_stream_cursor({13: 9, 12: 5}) == "12:5,13:9"
    assert format_stream_cursor({}) == "0:0"
    assert parse_stream_cursor(format_stream_cursor({7: 3, 2147483647: 2147483647})) == {
        7: 3,
        2147483647: 2147483647,
    }


@pytest.mark.parametrize(
    "raw",
    [
        "abc",
        "12",
        "12:",
        ":5",
        "12:-1",
        "-12:1",
        "12:5,",
        "12:5;13:9",
        "1.5:2",
        "١٢:٥",  # non-ASCII digits
        "2147483648:0",
        "1:2147483648",
        "1:1 OR 1=1",
        ",".join(f"{i}:0" for i in range(1, 23)),  # too many executions
        "1:" + "0" * 600,  # too long
    ],
)
def test_malformed_cursors_are_rejected(raw):
    with pytest.raises(ValidationAppError):
        parse_stream_cursor(raw)


async def test_malformed_cursor_is_a_422_over_http(independent_session_client):
    client = independent_session_client
    await client.post(
        "/api/v1/auth/register", json={"username": "cursor_http", "password": "hunter22222"}
    )
    login = await client.post(
        "/api/v1/auth/login", json={"username": "cursor_http", "password": "hunter22222"}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    conv_id = (await client.post("/api/v1/conversations", headers=headers, json={})).json()["id"]
    base = f"/api/v1/conversations/{conv_id}/messages/stream"

    assert (await client.get(f"{base}?cursor=nonsense", headers=headers)).status_code == 422
    assert (
        await client.get(base, headers={**headers, "Last-Event-ID": "1:x"})
    ).status_code == 422
    assert (await client.get(f"{base}?execution_id=1", headers=headers)).status_code == 422
    assert (
        await client.get(f"{base}?execution_id=1&sequence=-1", headers=headers)
    ).status_code == 422

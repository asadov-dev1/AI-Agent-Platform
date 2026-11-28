"""SSE wake-ups over Redis Pub/Sub (app/cache/event_notifier.py) with
PostgreSQL as the only source of truth.

Real PostgreSQL and the suite's real Redis. The route's real generator is
driven directly (see tests/api/test_realtime_progress.py for why).
Fallback polls are set very long in the "notification" tests, so a fast
delivery there can only have come from a notification; the fallback
tests disable publishing instead and show nothing is lost.
"""
import asyncio
import json
import time
from unittest.mock import AsyncMock

import pytest

import app.api.routes.realtime as realtime
from app.api.routes.realtime import stream_messages
from app.cache import event_notifier
from app.core.config import get_settings
from app.database.session import get_session_factory
from tests.execution_fixtures import (
    append_event,
    create_conversation,
    create_pending_execution,
    create_user,
)

pytestmark = pytest.mark.asyncio


def _request() -> AsyncMock:
    request = AsyncMock()
    request.is_disconnected = AsyncMock(return_value=False)
    return request


async def _open(session, name):
    user = await create_user(session, name)
    conversation_id = await create_conversation(session, user)
    execution_id = await create_pending_execution(session, user, conversation_id)
    return user, conversation_id, execution_id


async def _wait_healthy(timeout=5.0):
    notifier = event_notifier.get_notifier()
    async with asyncio.timeout(timeout):
        while not notifier.healthy:
            await asyncio.sleep(0.01)


class StreamReader:
    """Consumes a stream in the background, timestamping every frame."""

    def __init__(self, response):
        self._iterator = response.body_iterator
        self.frames: list[tuple[float, dict]] = []
        self._task = asyncio.create_task(self._run())

    async def _run(self):
        async for frame in self._iterator:
            self.frames.append((time.monotonic(), frame))

    def sequences(self, event_type):
        return [
            json.loads(f["data"])["sequence"] for _, f in self.frames if f["event"] == event_type
        ]

    async def wait_for(self, predicate, timeout):
        async with asyncio.timeout(timeout):
            while not predicate(self):
                await asyncio.sleep(0.005)
        return time.monotonic()

    async def close(self):
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        await self._iterator.aclose()


async def _commit_event(execution_id, event_type="tool_started"):
    async with get_session_factory()() as session:
        return await append_event(session, execution_id, event_type, {"tool_id": "calculator"})


async def test_notification_delivers_a_committed_event_without_waiting_for_a_poll(
    independent_session, monkeypatch
):
    monkeypatch.setattr(get_settings(), "sse_fallback_poll_seconds", 30.0)
    user, conv_id, exec_id = await _open(independent_session, "notify_fast")
    reader = StreamReader(await stream_messages(conv_id, _request(), user))
    try:
        await reader.wait_for(lambda r: r.frames, 5)
        await _wait_healthy()
        await asyncio.sleep(0.05)  # the stream is now parked on its 30 s wait
        committed_at = time.monotonic()
        sequence = await _commit_event(exec_id)
        delivered_at = await reader.wait_for(lambda r: sequence in r.sequences("tool_started"), 5)
    finally:
        await reader.close()
    assert delivered_at - committed_at < 1.0


async def test_dropped_notification_is_recovered_by_the_fallback_poll(
    independent_session, monkeypatch
):
    monkeypatch.setattr(get_settings(), "sse_fallback_poll_seconds", 0.3)

    async def dropped(conversation_ids):
        return None

    monkeypatch.setattr(event_notifier, "_publish", dropped)
    user, conv_id, exec_id = await _open(independent_session, "notify_dropped")
    reader = StreamReader(await stream_messages(conv_id, _request(), user))
    try:
        await reader.wait_for(lambda r: r.frames, 5)
        sequence = await _commit_event(exec_id)
        await reader.wait_for(lambda r: sequence in r.sequences("tool_started"), 5)
    finally:
        await reader.close()


async def test_duplicate_and_spurious_notifications_never_duplicate_events(
    independent_session, monkeypatch
):
    monkeypatch.setattr(get_settings(), "sse_fallback_poll_seconds", 30.0)
    user, conv_id, exec_id = await _open(independent_session, "notify_dup")
    reader = StreamReader(await stream_messages(conv_id, _request(), user))
    try:
        await reader.wait_for(lambda r: r.frames, 5)
        await _wait_healthy()
        first = await _commit_event(exec_id)
        second = await _commit_event(exec_id, "tool_completed")
        notifier = event_notifier.get_notifier()
        for _ in range(20):  # duplicates, delivered out of any order
            notifier.wake(conv_id)
            await asyncio.sleep(0.005)
        await reader.wait_for(lambda r: second in r.sequences("tool_completed"), 5)
        await asyncio.sleep(0.1)
    finally:
        await reader.close()
    assert reader.sequences("tool_started") == [first]
    assert reader.sequences("tool_completed") == [second]
    ordered = [
        json.loads(f["data"])["sequence"] for _, f in reader.frames
        if "id" in f and f["event"] not in ("stream_ready", "stream_end")
    ]
    assert ordered == sorted(ordered)


async def test_redis_outage_falls_back_to_fast_polling_and_commits_still_succeed(
    independent_session, monkeypatch
):
    settings = get_settings()
    # Nothing listens on this port: subscribing and publishing both fail.
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/14")
    monkeypatch.setattr(settings, "sse_fallback_poll_seconds", 30.0)
    monkeypatch.setattr(realtime, "POLL_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(event_notifier, "_publish_paused_until", 0.0)
    user, conv_id, exec_id = await _open(independent_session, "notify_outage")
    reader = StreamReader(await stream_messages(conv_id, _request(), user))
    try:
        await reader.wait_for(lambda r: r.frames, 5)
        assert event_notifier.get_notifier().healthy is False
        sequence = await _commit_event(exec_id)  # publish fails; the commit must not
        await reader.wait_for(lambda r: sequence in r.sequences("tool_started"), 5)
    finally:
        await reader.close()
        await event_notifier.drain()


async def test_resubscribe_wakes_every_waiter():
    notifier = event_notifier.ConversationNotifier()
    wake = notifier.register(424242)
    try:
        async with asyncio.timeout(5):
            await wake.wait()  # set by the (re)subscription itself
    finally:
        notifier.unregister(424242, wake)


async def test_publish_happens_only_after_commit_and_never_on_rollback(independent_session):
    user, conv_id, exec_id = await _open(independent_session, "notify_commit")
    notifier = event_notifier.ConversationNotifier()
    wake = notifier.register(conv_id)
    try:
        async with asyncio.timeout(5):
            while not notifier.healthy:
                await asyncio.sleep(0.01)
        wake.clear()
        factory = get_session_factory()
        from app.repositories.execution_event_repository import ExecutionEventRepository

        async with factory() as session:
            await ExecutionEventRepository(session).append(exec_id, "tool_started", {})
            await asyncio.sleep(0.2)
            assert not wake.is_set(), "notified before commit"
            await session.rollback()
        await asyncio.sleep(0.2)
        assert not wake.is_set(), "notified for a rolled-back event"

        async with factory() as session:
            await ExecutionEventRepository(session).append(exec_id, "tool_started", {})
            await session.commit()
        async with asyncio.timeout(2):
            await wake.wait()
    finally:
        notifier.unregister(conv_id, wake)


def test_channels_are_namespaced_by_redis_database(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "redis_url", "redis://h:6379/12")
    e2e = event_notifier.channel_for(7)
    monkeypatch.setattr(settings, "redis_url", "redis://h:6379/0")
    assert event_notifier.channel_for(7) != e2e and e2e.endswith(":12:sse:conv:7")

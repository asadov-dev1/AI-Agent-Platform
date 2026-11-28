"""Low-latency wake-ups for the SSE stream over Redis Pub/Sub.

PostgreSQL's ``execution_events`` log is the only source of truth. This
module carries no event data at all: a notification is just "something
was committed in conversation N", published after the commit, and its
only effect is that SSE streams of that conversation re-read the log from
their cursor immediately instead of at their next fallback poll.

Consequences, by design:

* A lost notification (Redis down, publisher crashed between commit and
  publish, subscriber reconnecting) delays delivery until the stream's
  fallback poll; it never loses an event.
* A duplicate or spurious notification costs one extra cursor read; the
  cursor (``sequence > last``) makes delivery exactly-once and ordered.
* Nothing private crosses Redis: channels name a conversation id, payloads
  are empty, and every read after a wake-up is ownership-scoped as before.

Publish side: ExecutionEventRepository calls ``note_conversation`` for
every event it writes; the conversation ids collected in a transaction are
published once, from an ``after_commit`` hook, as fire-and-forget tasks
(same pattern as push_service). Publishing never raises into the request
or the worker; ``drain`` gives a worker loop's publishes a bounded chance
to finish before asyncio.run() tears that loop down.

Subscribe side: one ``ConversationNotifier`` per event loop holds ONE
pattern subscription for all of that process's streams (not a connection
per stream) and wakes the waiters registered for a conversation. Each API
process subscribes independently, so any number of API workers receive
every notification.
"""
from __future__ import annotations

import asyncio
import time
import weakref
from urllib.parse import urlsplit

from redis.asyncio import Redis
from sqlalchemy import event

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_SESSION_KEY = "sse_notify_conversations"
_HOOKED_KEY = "sse_notify_hooked"
_PUBLISH_TIMEOUT_SECONDS = 0.5
# After a publish failure, publishing pauses this long: an outage must not
# pile up one doomed task per commit. Streams poll meanwhile.
_PUBLISH_BACKOFF_SECONDS = 5.0
_RECONNECT_MIN_SECONDS = 0.5
_RECONNECT_MAX_SECONDS = 10.0

_tasks: set[asyncio.Task] = set()
_publish_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Redis]" = (
    weakref.WeakKeyDictionary()
)
_publish_paused_until = 0.0


def _namespace() -> str:
    """Pub/Sub channels are global to a Redis server, not per database
    index, so the index the deployment uses is part of the channel name:
    live, pytest and E2E environments sharing one Redis never wake each
    other's streams."""
    path = urlsplit(get_settings().redis_url).path.strip("/") or "0"
    return f"aiagent:{path}:sse:conv"


def channel_for(conversation_id: int) -> str:
    return f"{_namespace()}:{conversation_id}"


# --- publish side -----------------------------------------------------------


def note_conversation(session, conversation_id: int | None) -> None:
    """Records that the session's current transaction wrote an event for
    ``conversation_id``; it is announced once, only if the transaction
    commits. ``session`` may be an AsyncSession or a sync Session."""
    if conversation_id is None:
        return
    sync_session = getattr(session, "sync_session", session)
    if not sync_session.info.get(_HOOKED_KEY):
        # Registered once per session; both hooks no-op when nothing is
        # pending, so a session may commit and roll back many times.
        sync_session.info[_HOOKED_KEY] = True
        event.listen(sync_session, "after_commit", _after_commit)
        event.listen(sync_session, "after_rollback", _after_rollback)
    sync_session.info.setdefault(_SESSION_KEY, set()).add(conversation_id)


def _after_rollback(sync_session) -> None:
    sync_session.info.pop(_SESSION_KEY, None)


def _after_commit(sync_session) -> None:
    pending = sync_session.info.pop(_SESSION_KEY, None)
    if not pending or time.monotonic() < _publish_paused_until:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # committed outside an event loop: nothing to wake here
        return
    task = loop.create_task(_publish(sorted(pending)))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def _publish_client(loop: asyncio.AbstractEventLoop) -> Redis:
    # One client per event loop: a Celery task's loop dies with the task,
    # and a connection bound to a dead loop cannot be reused.
    client = _publish_clients.get(loop)
    if client is None:
        client = Redis.from_url(
            get_settings().redis_url,
            socket_timeout=_PUBLISH_TIMEOUT_SECONDS,
            socket_connect_timeout=_PUBLISH_TIMEOUT_SECONDS,
        )
        _publish_clients[loop] = client
    return client


async def _publish(conversation_ids: list[int]) -> None:
    global _publish_paused_until
    try:
        client = _publish_client(asyncio.get_running_loop())
        async with asyncio.timeout(_PUBLISH_TIMEOUT_SECONDS * 2):
            for conversation_id in conversation_ids:
                await client.publish(channel_for(conversation_id), "")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        _publish_paused_until = time.monotonic() + _PUBLISH_BACKOFF_SECONDS
        logger.warning("sse_notify_publish_failed", extra={"error_type": type(exc).__name__})


async def drain(timeout: float = 1.0) -> None:
    """Bounded wait for this loop's pending publishes, then closes the
    loop's publish client (called by run_async before teardown)."""
    loop = asyncio.get_running_loop()
    pending = [t for t in list(_tasks) if not t.done() and t.get_loop() is loop]
    if pending:
        _done, still = await asyncio.wait(pending, timeout=timeout)
        for task in still:
            task.cancel()
        if still:
            await asyncio.gather(*still, return_exceptions=True)
    client = _publish_clients.pop(loop, None)
    if client is not None:
        try:
            await client.aclose()
        except Exception:
            pass


# --- subscribe side ---------------------------------------------------------


class ConversationNotifier:
    """Process-wide (per event loop) fan-out of conversation wake-ups.

    The listener task starts with the first registered waiter and stops
    when the last one leaves. ``healthy`` is True only while a
    subscription is confirmed; streams use it to pick their fallback poll
    interval.
    """

    def __init__(self) -> None:
        self._waiters: dict[int, set[asyncio.Event]] = {}
        self._task: asyncio.Task | None = None
        self.healthy = False

    def register(self, conversation_id: int) -> asyncio.Event:
        wake = asyncio.Event()
        self._waiters.setdefault(conversation_id, set()).add(wake)
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._listen())
        return wake

    def unregister(self, conversation_id: int, wake: asyncio.Event) -> None:
        waiters = self._waiters.get(conversation_id)
        if waiters is not None:
            waiters.discard(wake)
            if not waiters:
                del self._waiters[conversation_id]
        if not self._waiters and self._task is not None:
            self._task.cancel()
            self._task = None
            self.healthy = False

    def wake(self, conversation_id: int) -> None:
        for wake in self._waiters.get(conversation_id, ()):
            wake.set()

    def _wake_all(self) -> None:
        for waiters in self._waiters.values():
            for wake in waiters:
                wake.set()

    async def _listen(self) -> None:
        prefix = _namespace() + ":"
        delay = _RECONNECT_MIN_SECONDS
        while True:
            client = Redis.from_url(
                get_settings().redis_url,
                decode_responses=True,
                socket_connect_timeout=2,
                # Pings an idle subscription so a silently dead connection
                # is detected and replaced instead of waiting forever.
                health_check_interval=10,
            )
            pubsub = client.pubsub()
            try:
                await pubsub.psubscribe(prefix + "*")
                self.healthy = True
                delay = _RECONNECT_MIN_SECONDS
                # Anything committed while unsubscribed was not announced.
                self._wake_all()
                async for message in pubsub.listen():
                    if message.get("type") != "pmessage":
                        continue
                    suffix = str(message.get("channel", ""))[len(prefix):]
                    if suffix.isdecimal():
                        self.wake(int(suffix))
                raise ConnectionError("subscription ended")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self.healthy:
                    logger.warning(
                        "sse_notify_subscription_lost", extra={"error_type": type(exc).__name__}
                    )
                self.healthy = False
                await asyncio.sleep(delay)
                delay = min(delay * 2, _RECONNECT_MAX_SECONDS)
            finally:
                self.healthy = False
                try:
                    await pubsub.aclose()
                    await client.aclose()
                except Exception:
                    pass


_notifiers: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, ConversationNotifier]" = (
    weakref.WeakKeyDictionary()
)


def get_notifier() -> ConversationNotifier:
    loop = asyncio.get_running_loop()
    notifier = _notifiers.get(loop)
    if notifier is None:
        notifier = _notifiers[loop] = ConversationNotifier()
    return notifier

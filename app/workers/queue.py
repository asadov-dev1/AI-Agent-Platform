"""Celery-backed implementation of services.task_queue.TaskQueue.

This is the only file that connects the service layer to Celery. If
Celery were ever replaced, only this adapter and celery_app.py/tasks.py
would need to change -- ChatService is untouched.
"""
import asyncio

from sqlalchemy import event

from app.core.config import get_settings
from app.core.logging import get_logger
from app.workers.celery_app import celery_app

logger = get_logger(__name__)

# How long a request may spend handing the dispatch hint to the broker.
# The hint is an optimisation only; a slow or absent broker must never
# hold up the HTTP response.
DISPATCH_HINT_TIMEOUT_SECONDS = 0.5


def _publish_dispatch_hint() -> None:
    settings = get_settings()
    celery_app.send_task(
        "app.workers.tasks.process_outbox",
        kwargs={"limit": settings.outbox_batch_size},
        queue=settings.queue_control,
        # A hint that waited longer than one Beat interval is redundant:
        # the periodic poller has already done the same work by then.
        expires=settings.outbox_poll_interval_seconds,
        retry=False,
    )


async def request_outbox_dispatch() -> bool:
    """Ask a worker to run the outbox poller now, right after a commit.

    Without this, committed work waits for the next Beat tick (on average
    half of OUTBOX_POLL_INTERVAL_SECONDS, measured at ~1.9 s of a ~2.0 s
    stub-LLM round trip). The hint runs the SAME process_outbox task Beat
    runs, so delivery semantics are unchanged: rows are claimed with
    SELECT ... FOR UPDATE SKIP LOCKED, concurrent pollers cannot publish a
    row twice, and the worker's status guard absorbs any at-least-once
    republish. The committed outbox row stays the durable hand-off: if
    the hint fails, Beat delivers on its next tick exactly as before.

    Best effort. Never raises; returns whether the hint was published.
    """
    try:
        await asyncio.wait_for(
            asyncio.to_thread(_publish_dispatch_hint), DISPATCH_HINT_TIMEOUT_SECONDS
        )
        return True
    except Exception as exc:  # broker down, timeout, misconfiguration
        logger.warning(
            "outbox_dispatch_hint_failed",
            extra={"error_type": type(exc).__name__},
        )
        return False


_HINT_PENDING_KEY = "outbox_dispatch_hint_pending"
_HINT_HOOKED_KEY = "outbox_dispatch_hint_hooked"
_hint_tasks: set[asyncio.Task] = set()


def schedule_dispatch_after_commit(session) -> None:
    """Sends request_outbox_dispatch() once the session's current
    transaction commits (never on rollback): the same hint ChatService
    sends explicitly, for every other producer of outbox rows (sandbox,
    code execution, browser, marketplace tools, background jobs).

    Called by OutboxRepository when it adds a row, so no producer can
    forget it, and a hint can never run before its row is durable. One
    hint per commit, however many rows it added. Fire-and-forget: the
    commit never waits for the broker (the hint is also capped at
    DISPATCH_HINT_TIMEOUT_SECONDS and never raises). ``drain`` gives a
    worker loop's hints a bounded chance to finish before teardown.
    """
    sync_session = getattr(session, "sync_session", session)
    if not sync_session.info.get(_HINT_HOOKED_KEY):
        sync_session.info[_HINT_HOOKED_KEY] = True
        event.listen(sync_session, "after_commit", _hint_after_commit)
        event.listen(sync_session, "after_rollback", _hint_after_rollback)
    sync_session.info[_HINT_PENDING_KEY] = True


def _hint_after_rollback(sync_session) -> None:
    sync_session.info.pop(_HINT_PENDING_KEY, None)


def _hint_after_commit(sync_session) -> None:
    if not sync_session.info.pop(_HINT_PENDING_KEY, None):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return  # no loop to run the hint on; Beat dispatches as before
    task = loop.create_task(request_outbox_dispatch())
    _hint_tasks.add(task)
    task.add_done_callback(_hint_tasks.discard)


async def drain(timeout: float = DISPATCH_HINT_TIMEOUT_SECONDS * 2) -> None:
    """Bounded wait for this loop's pending hints (run_async teardown)."""
    loop = asyncio.get_running_loop()
    pending = [t for t in list(_hint_tasks) if not t.done() and t.get_loop() is loop]
    if not pending:
        return
    _done, still = await asyncio.wait(pending, timeout=timeout)
    for task in still:
        task.cancel()
    if still:
        await asyncio.gather(*still, return_exceptions=True)


class CeleryTaskQueue:
    def enqueue_chat_task(self, message_id: int, request_id: str | None = None) -> None:
        celery_app.send_task(
            "app.workers.tasks.process_chat_message", args=[message_id, request_id]
        )

    async def request_outbox_dispatch(self) -> bool:
        return await request_outbox_dispatch()

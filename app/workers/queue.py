"""Celery-backed implementation of services.task_queue.TaskQueue.

This is the only file that connects the service layer to Celery. If
Celery were ever replaced, only this adapter and celery_app.py/tasks.py
would need to change -- ChatService is untouched.
"""
import asyncio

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


class CeleryTaskQueue:
    def enqueue_chat_task(self, message_id: int, request_id: str | None = None) -> None:
        celery_app.send_task(
            "app.workers.tasks.process_chat_message", args=[message_id, request_id]
        )

    async def request_outbox_dispatch(self) -> bool:
        return await request_outbox_dispatch()

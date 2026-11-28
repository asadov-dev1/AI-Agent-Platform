"""The ONE place Celery tasks cross into async application code.

Every task MUST route through run_async(). Nothing else in
workers/tasks.py is permitted to call asyncio.run(), create an event
loop, or open a database session directly -- that consistency is what
prevents event-loop and session leakage between task executions.

Each call creates a brand new event loop, and any resources acquired
inside `coro_factory` (DB sessions, HTTP clients) must be opened and
closed within that same call via `async with` -- see tasks.py for the
pattern every task follows.
"""
import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import TypeVar

T = TypeVar("T")

# True while code runs inside run_async(). Tasks spawned from that code
# inherit it (asyncio copies the context), so after-commit delivery can
# tell it must not touch the process-wide pooled engine.
in_worker_loop: ContextVar[bool] = ContextVar("in_worker_loop", default=False)


def run_async(coro_factory: Callable[[], Awaitable[T]]) -> T:
    """Runs one coroutine to completion in a fresh, isolated event loop.

    asyncio.run() is used deliberately instead of a shared per-worker
    loop: it guarantees the loop (and everything created inside it) is
    torn down after every single task, so a task that fails mid-await
    can never leave state that leaks into the next task on this thread.
    """
    return asyncio.run(_with_delivery_drain(coro_factory))


async def _with_delivery_drain(coro_factory: Callable[[], Awaitable[T]]) -> T:
    """After-commit email and push sends are fire-and-forget tasks; give
    them a bounded chance to finish before the loop is torn down."""
    from app.core.config import get_settings
    from app.services import email_service, push_service

    in_worker_loop.set(True)
    try:
        return await coro_factory()
    finally:
        try:
            await email_service.drain(get_settings().smtp_timeout_seconds + 5)
        finally:
            try:
                await push_service.drain(get_settings().push_drain_timeout_seconds)
            finally:
                from app.cache import event_notifier

                from app.workers import queue as dispatch_queue

                try:
                    await event_notifier.drain()
                finally:
                    await dispatch_queue.drain()

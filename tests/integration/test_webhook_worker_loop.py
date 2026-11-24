"""Webhook Celery tasks run in a fresh run_async() loop per execution.

Regression (found 2026-11-24 in the isolated E2E worker): deliver_due and
purge_old_deliveries opened sessions on the process-wide *pooled* engine, so
a connection created in one task's loop was handed to the next task's loop
and asyncpg raised "... attached to a different loop" on every later run.
These tests use real PostgreSQL and call the task bodies exactly as Celery
does: through async_bridge.run_async, repeatedly, from worker threads.
"""
from concurrent.futures import ThreadPoolExecutor

from app.services import webhook_service
from app.workers.async_bridge import run_async


def _run_in_thread(fn):
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(fn).result(timeout=60)


def test_deliver_due_survives_consecutive_worker_loops():
    # The autouse fixture has already put a pooled connection on another
    # loop; without the fix the first or second call raises RuntimeError.
    results = [_run_in_thread(lambda: run_async(webhook_service.deliver_due)) for _ in range(3)]
    assert results == [0, 0, 0]


def test_purge_old_deliveries_survives_consecutive_worker_loops():
    results = [_run_in_thread(lambda: run_async(webhook_service.purge_old_deliveries)) for _ in range(3)]
    assert results == [0, 0, 0]

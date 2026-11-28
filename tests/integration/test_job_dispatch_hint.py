"""The post-commit dispatch hint for non-chat outbox producers (background
jobs, sandbox / code / browser runs, marketplace tools), on real
PostgreSQL.

The hint (app/workers/queue.py, schedule_dispatch_after_commit) is
scheduled by OutboxRepository itself, so these tests drive the real
repositories and commit real transactions. The broker is replaced by
counting/failing stand-ins.
"""
import asyncio
import time

import pytest
from sqlalchemy import delete, select

from app.database.session import new_worker_session_context
from app.domain.conversations.models import Outbox
from app.domain.jobs.models import BackgroundJob
from app.repositories.job_repository import JobRepository
from app.repositories.outbox_repository import OutboxRepository
from app.workers import queue as queue_module
from app.workers import tasks as tasks_module

pytestmark = pytest.mark.asyncio


@pytest.fixture
def hints(monkeypatch):
    calls = []

    async def counting_hint():
        calls.append(time.monotonic())
        return True

    monkeypatch.setattr(queue_module, "request_outbox_dispatch", counting_hint)
    return calls


@pytest.fixture
async def clean_jobs():
    yield
    async with new_worker_session_context() as session:
        await session.execute(delete(Outbox).where(Outbox.job_id.is_not(None)))
        await session.execute(delete(BackgroundJob))
        await session.commit()


async def _settle():
    await asyncio.sleep(0.05)  # let fire-and-forget hint tasks run


async def test_one_hint_per_commit_and_only_after_commit(hints, clean_jobs):
    async with new_worker_session_context() as session:
        jobs = JobRepository(session)
        await jobs.enqueue("evaluation_run", {"n": 1}, None)
        await jobs.enqueue("evaluation_run", {"n": 2}, None)
        await _settle()
        assert hints == [], "a hint before commit could race the row"
        await session.commit()
    await _settle()
    assert len(hints) == 1


async def test_rolled_back_rows_send_no_hint(hints, clean_jobs):
    async with new_worker_session_context() as session:
        await JobRepository(session).enqueue("evaluation_run", {}, None)
        await session.rollback()
    await _settle()
    assert hints == []


async def test_chat_rows_are_left_to_chat_service_hint(hints, monkeypatch):
    calls = []
    monkeypatch.setattr(
        queue_module, "schedule_dispatch_after_commit", lambda session: calls.append(session)
    )
    repo = OutboxRepository(session=None)  # _hint_dispatch never touches the session for chat
    repo._hint_dispatch("chat")
    repo._hint_dispatch("job")
    assert len(calls) == 1


async def test_a_hung_broker_never_delays_the_commit(monkeypatch, clean_jobs):
    monkeypatch.setattr(queue_module, "DISPATCH_HINT_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(queue_module.celery_app, "send_task", lambda *a, **kw: time.sleep(1))
    async with new_worker_session_context() as session:
        await JobRepository(session).enqueue("evaluation_run", {}, None)
        started = time.perf_counter()
        await session.commit()
        commit_seconds = time.perf_counter() - started
        await queue_module.drain()
    assert commit_seconds < 0.1


async def test_broker_failure_leaves_the_row_for_the_periodic_poller(monkeypatch, clean_jobs):
    def broker_down(*_a, **_kw):
        raise ConnectionError("broker down")

    monkeypatch.setattr(queue_module.celery_app, "send_task", broker_down)
    async with new_worker_session_context() as session:
        job = await JobRepository(session).enqueue("evaluation_run", {}, None)
        await session.commit()  # must succeed although the hint fails
        await queue_module.drain()
        job_id = job.id

    async with new_worker_session_context() as session:
        row = (await session.execute(select(Outbox).where(Outbox.job_id == job_id))).scalar_one()
        assert row.status == "pending"

    # Delayed polling: the next Beat tick publishes it exactly as before.
    published = []
    monkeypatch.setattr(
        tasks_module.celery_app, "send_task", lambda name, **kw: published.append((name, kw))
    )
    await tasks_module._process_outbox_async(limit=50)
    assert [name for name, _ in published] == ["app.workers.tasks.process_job"]


async def test_duplicate_hints_publish_each_row_once(monkeypatch, clean_jobs):
    async with new_worker_session_context() as session:
        await JobRepository(session).enqueue("evaluation_run", {}, None)
        await session.commit()

    published = []

    def slow_send(name, **kw):
        time.sleep(0.05)  # widen the window in which pollers overlap
        published.append(name)

    monkeypatch.setattr(tasks_module.celery_app, "send_task", slow_send)
    # Several hints (plus the Beat tick) running process_outbox at once.
    await asyncio.gather(*(tasks_module._process_outbox_async(limit=50) for _ in range(4)))
    assert published == ["app.workers.tasks.process_job"]

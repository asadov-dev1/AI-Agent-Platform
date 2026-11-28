"""Background job lifecycle and outbox dispatch (app/workers/jobs.py)."""
import asyncio
from unittest.mock import call, patch

import pytest
from sqlalchemy import select, text

from app.core.config import get_settings
from app.core.exceptions import ValidationAppError
from app.domain.conversations.models import Outbox
from app.domain.jobs.models import BackgroundJob
from app.repositories.job_repository import JobRepository
from app.workers import jobs as jobs_module
from app.workers import tasks as tasks_module
from app.workers.jobs import JobHandler, recover_stale_jobs, run_job


@pytest.fixture
def handler(monkeypatch):
    """Registers a scriptable 'test_job' handler for the test's duration."""
    state = {"ran": 0, "failures": [], "behaviour": None}

    async def run(session, job):
        state["ran"] += 1
        if state["behaviour"] is not None:
            await state["behaviour"](session, job)

    async def on_failure(session, job, status, error):
        state["failures"].append((status, error))

    monkeypatch.setitem(
        jobs_module.JOB_HANDLERS,
        "test_job",
        JobHandler(run=run, on_failure=on_failure, timeout_seconds=lambda: state.get("timeout", 5)),
    )
    return state


async def _enqueue(session, job_type="test_job") -> int:
    job = await JobRepository(session).enqueue(job_type, {"n": 1}, None)
    await session.commit()
    return job.id


async def _job(session, job_id) -> BackgroundJob:
    session.expire_all()
    return (await session.execute(select(BackgroundJob).where(BackgroundJob.id == job_id))).scalar_one()


async def test_job_runs_once_and_completes(independent_session, handler):
    job_id = await _enqueue(independent_session)
    assert await run_job(job_id) == "completed"
    assert await run_job(job_id) == "skipped"
    job = await _job(independent_session, job_id)
    assert job.status == "completed" and job.attempts == 1
    assert job.started_at is not None and job.completed_at is not None
    assert handler["ran"] == 1 and handler["failures"] == []


async def test_concurrent_deliveries_run_the_job_exactly_once(independent_session, handler):
    job_id = await _enqueue(independent_session)
    outcomes = await asyncio.gather(*(run_job(job_id) for _ in range(4)))
    assert sorted(outcomes) == ["completed", "skipped", "skipped", "skipped"]
    assert handler["ran"] == 1


async def test_handler_error_fails_the_job_without_leaking_internals(independent_session, handler):
    async def boom(session, job):
        raise RuntimeError("password=hunter2 in a stack trace")

    handler["behaviour"] = boom
    job_id = await _enqueue(independent_session)
    assert await run_job(job_id) == "failed"
    job = await _job(independent_session, job_id)
    assert job.status == "failed" and job.error == "Internal error"
    assert handler["failures"] == [("failed", "Internal error")]


async def test_application_errors_keep_their_user_facing_message(independent_session, handler):
    async def invalid(session, job):
        raise ValidationAppError("The input is not usable")

    handler["behaviour"] = invalid
    job_id = await _enqueue(independent_session)
    assert await run_job(job_id) == "failed"
    assert (await _job(independent_session, job_id)).error == "The input is not usable"


async def test_job_deadline_is_enforced(independent_session, handler):
    async def slow(session, job):
        await asyncio.sleep(30)

    handler["behaviour"] = slow
    handler["timeout"] = 0.2
    job_id = await _enqueue(independent_session)
    assert await asyncio.wait_for(run_job(job_id), timeout=5) == "failed"
    job = await _job(independent_session, job_id)
    assert job.status == "failed" and "time limit" in job.error


async def test_cancelling_a_running_job_stops_it(independent_session, handler, monkeypatch):
    monkeypatch.setattr(get_settings(), "job_heartbeat_interval_seconds", 0.1)
    started = asyncio.Event()
    observed = {"cancelled": False}

    async def long_running(session, job):
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            observed["cancelled"] = True
            raise

    handler["behaviour"] = long_running
    job_id = await _enqueue(independent_session)
    worker = asyncio.create_task(run_job(job_id))
    await started.wait()
    assert await JobRepository(independent_session).cancel(job_id)
    await independent_session.commit()

    assert await asyncio.wait_for(worker, timeout=5) == "cancelled"
    assert observed["cancelled"] is True
    assert (await _job(independent_session, job_id)).status == "cancelled"
    assert handler["failures"] == [("cancelled", "Cancelled")]


async def test_unsupported_job_type_is_failed_not_retried(independent_session):
    job_id = await _enqueue(independent_session, job_type="no_such_type")
    assert await run_job(job_id) == "failed"
    assert "unsupported job type" in (await _job(independent_session, job_id)).error


async def test_missing_job_is_a_noop():
    assert await run_job(987654) == "skipped"


async def test_stale_running_job_is_failed_by_the_reaper(independent_session, handler, monkeypatch):
    monkeypatch.setattr(get_settings(), "job_stale_after_seconds", 60.0)
    fresh = await _enqueue(independent_session)
    stale = await _enqueue(independent_session)
    repo = JobRepository(independent_session)
    assert await repo.claim(fresh) and await repo.claim(stale)
    await independent_session.execute(
        text("UPDATE background_jobs SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
        {"id": stale},
    )
    await independent_session.commit()

    assert await recover_stale_jobs() == 1
    assert (await _job(independent_session, stale)).status == "failed"
    assert (await _job(independent_session, fresh)).status == "running"
    assert handler["failures"] == [("failed", "The worker running this job stopped responding")]


async def test_outbox_poller_publishes_job_rows(independent_session, handler):
    job_id = await _enqueue(independent_session)
    with patch.object(tasks_module.celery_app, "send_task") as send_task:
        assert await tasks_module._process_outbox_async() == 1
        assert await tasks_module._process_outbox_async() == 0  # delivered exactly once
    # The enqueue commit's dispatch hint (process_outbox on the control
    # queue, app/workers/queue.py) may land inside this patch; the job
    # itself must be published exactly once.
    job_calls = [c for c in send_task.call_args_list if c.args[0] == "app.workers.tasks.process_job"]
    assert job_calls == [call("app.workers.tasks.process_job", args=[job_id])]
    assert {c.args[0] for c in send_task.call_args_list} <= {
        "app.workers.tasks.process_job", "app.workers.tasks.process_outbox"
    }
    row = (await independent_session.execute(select(Outbox).where(Outbox.job_id == job_id))).scalar_one()
    assert row.status == "delivered"


async def test_broker_failure_keeps_the_job_row_pending(independent_session, handler):
    job_id = await _enqueue(independent_session)
    with patch.object(tasks_module.celery_app, "send_task", side_effect=ConnectionError("down")):
        assert await tasks_module._process_outbox_async() == 0
    row = (await independent_session.execute(select(Outbox).where(Outbox.job_id == job_id))).scalar_one()
    assert row.status == "pending" and row.attempts == 1
    assert (await _job(independent_session, job_id)).status == "queued"


async def test_invalid_job_outbox_payload_fails_the_job_terminally(independent_session, handler):
    job_id = await _enqueue(independent_session)
    await independent_session.execute(
        text("UPDATE outbox SET payload = '{\"job_id\": 999999}'::jsonb WHERE job_id = :id"),
        {"id": job_id},
    )
    await independent_session.commit()
    with patch.object(tasks_module.celery_app, "send_task") as send_task:
        await tasks_module._process_outbox_async()
    send_task.assert_not_called()
    job = await _job(independent_session, job_id)
    assert job.status == "failed"
    assert handler["failures"] and handler["failures"][0][0] == "failed"


async def test_outbox_rejects_rows_with_zero_or_two_targets(independent_session):
    from app.repositories.outbox_repository import OutboxRepository

    repo = OutboxRepository(independent_session)
    with pytest.raises(ValueError):
        await repo.add(task_type="job", payload={})
    with pytest.raises(ValueError):
        await repo.add(task_type="job", payload={}, job_id=1, message_id=1)


async def test_requeue_is_fenced_by_attempt_and_redispatches(independent_session, handler, monkeypatch):
    """A resumable job is re-queued (not failed) when its worker dies; the
    old attempt can no longer heartbeat or finish the new one."""
    monkeypatch.setattr(get_settings(), "job_stale_after_seconds", 60.0)
    monkeypatch.setattr(get_settings(), "job_max_attempts", 3)
    monkeypatch.setitem(
        jobs_module.JOB_HANDLERS,
        "resumable_job",
        JobHandler(
            run=jobs_module.JOB_HANDLERS["test_job"].run,
            on_failure=jobs_module.JOB_HANDLERS["test_job"].on_failure,
            timeout_seconds=lambda: 5,
            resumable=True,
        ),
    )
    s = independent_session
    job_id = await _enqueue(s, job_type="resumable_job")
    repo = JobRepository(s)
    # Deliver the first dispatch so a 'delivered' outbox row exists.
    with patch.object(tasks_module.celery_app, "send_task"):
        assert await tasks_module._process_outbox_async() == 1
    assert await repo.claim(job_id)
    await s.commit()
    await s.execute(
        text("UPDATE background_jobs SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
        {"id": job_id},
    )
    await s.commit()

    assert await recover_stale_jobs() == 1
    job = await _job(s, job_id)
    assert job.status == "queued" and job.attempts == 1 and job.heartbeat_at is None
    assert handler["failures"] == []

    # Re-dispatched through the outbox exactly once.
    with patch.object(tasks_module.celery_app, "send_task") as send_task:
        assert await tasks_module._process_outbox_async() == 1
    send_task.assert_called_once_with("app.workers.tasks.process_job", args=[job_id])

    assert await repo.claim(job_id)  # attempt 2
    await s.commit()
    assert await repo.heartbeat(job_id, attempt=2) is True
    assert await repo.heartbeat(job_id, attempt=1) is False  # superseded worker is fenced
    assert await repo.finish(job_id, "completed", attempt=1) is False
    assert (await _job(s, job_id)).status == "running"
    assert await repo.finish(job_id, "completed", attempt=2) is True
    await s.commit()


async def test_resumable_job_out_of_attempts_is_failed(independent_session, handler, monkeypatch):
    monkeypatch.setattr(get_settings(), "job_stale_after_seconds", 60.0)
    monkeypatch.setattr(get_settings(), "job_max_attempts", 1)
    monkeypatch.setitem(
        jobs_module.JOB_HANDLERS,
        "resumable_job",
        JobHandler(
            run=jobs_module.JOB_HANDLERS["test_job"].run,
            on_failure=jobs_module.JOB_HANDLERS["test_job"].on_failure,
            timeout_seconds=lambda: 5,
            resumable=True,
        ),
    )
    s = independent_session
    job_id = await _enqueue(s, job_type="resumable_job")
    assert await JobRepository(s).claim(job_id)
    await s.execute(
        text("UPDATE background_jobs SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
        {"id": job_id},
    )
    await s.commit()
    assert await recover_stale_jobs() == 1
    assert (await _job(s, job_id)).status == "failed"
    assert handler["failures"] == [("failed", "The worker running this job stopped responding")]

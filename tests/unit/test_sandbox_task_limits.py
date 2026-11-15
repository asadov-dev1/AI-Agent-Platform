"""process_sandbox gets its own Celery time limits, derived from the
sandbox's validated ``timeout_seconds``; every other task keeps the global
limits. No database, broker or Docker is used here -- the real-PostgreSQL
behaviour is covered by tests/integration/test_sandbox_task_deadline.py.
"""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.core.config import get_settings
from app.core.sandbox_runtime import (
    SANDBOX_CLEANUP_PROBE_TIMEOUT_SECONDS,
    SANDBOX_CLEANUP_TIMEOUT_SECONDS,
    SANDBOX_MAX_TIMEOUT_SECONDS,
    sandbox_task_time_limits,
)
from app.workers import tasks as tasks_module
from app.workers.celery_app import celery_app

_CLEANUP_CYCLE = SANDBOX_CLEANUP_TIMEOUT_SECONDS + SANDBOX_CLEANUP_PROBE_TIMEOUT_SECONDS


def test_short_sandbox_limits():
    limits = sandbox_task_time_limits(1)
    assert (limits.deadline_seconds, limits.soft_seconds, limits.hard_seconds) == (
        31,
        61,
        91,
    )


def test_maximum_duration_sandbox_limits():
    limits = sandbox_task_time_limits(SANDBOX_MAX_TIMEOUT_SECONDS)
    assert SANDBOX_MAX_TIMEOUT_SECONDS == 300
    assert (limits.deadline_seconds, limits.soft_seconds, limits.hard_seconds) == (
        330,
        360,
        390,
    )


@pytest.mark.parametrize("timeout", [1, 30, 45, 60, 299, 300])
def test_limits_leave_room_for_cleanup_at_every_layer(timeout):
    limits = sandbox_task_time_limits(timeout)
    # The container deadline plus one full kill/remove/probe cycle fits
    # inside the task deadline, so ordinary timeout cleanup is never cut.
    assert limits.deadline_seconds > timeout + _CLEANUP_CYCLE
    # Cancellation at the task deadline triggers a second cleanup cycle,
    # which fits before the soft limit; the hard limit comes last.
    assert limits.soft_seconds > limits.deadline_seconds + _CLEANUP_CYCLE
    assert limits.hard_seconds > limits.soft_seconds
    # The worker is gone before the orphan reaper would treat it as dead.
    assert limits.hard_seconds < timeout + get_settings().sandbox_reaper_grace_seconds


@pytest.mark.parametrize(
    "value, effective",
    [
        (0, 1),
        (-5, 1),
        (10**9, SANDBOX_MAX_TIMEOUT_SECONDS),
        (None, SANDBOX_MAX_TIMEOUT_SECONDS),
        (True, SANDBOX_MAX_TIMEOUT_SECONDS),
        (12.5, SANDBOX_MAX_TIMEOUT_SECONDS),
        ("30", SANDBOX_MAX_TIMEOUT_SECONDS),
    ],
)
def test_invalid_timeout_is_bounded_never_unlimited(value, effective):
    assert sandbox_task_time_limits(value) == sandbox_task_time_limits(effective)


def test_process_sandbox_task_defaults_cover_the_maximum_timeout():
    task = celery_app.tasks["app.workers.tasks.process_sandbox"]
    assert task.soft_time_limit == 360
    assert task.time_limit == 390


def test_global_limits_are_unchanged_for_every_other_task():
    settings = get_settings()
    assert celery_app.conf.task_soft_time_limit == settings.celery_task_soft_time_limit
    assert celery_app.conf.task_time_limit == settings.celery_task_time_limit

    app_tasks = {
        name: task
        for name, task in celery_app.tasks.items()
        if name.startswith("app.workers.tasks.")
    }
    assert "app.workers.tasks.process_chat_message" in app_tasks
    for name, task in app_tasks.items():
        if name == "app.workers.tasks.process_sandbox":
            continue
        # None means "use the global limit from celery_app.conf".
        assert task.soft_time_limit is None, name
        assert task.time_limit is None, name


class _FakeSession:
    async def commit(self) -> None:
        pass

    async def rollback(self) -> None:
        pass


class _FakeOutboxRepository:
    def __init__(self, entries):
        self.entries = {entry.outbox_id: entry for entry in entries}

    async def get_pending(self, limit: int = 100):
        return [e for e in self.entries.values() if e.status == "pending"][:limit]

    async def claim_pending(self, outbox_id: int):
        entry = self.entries[outbox_id]
        entry.status = "delivering"
        return entry

    async def mark_delivered(self, outbox_id: int) -> bool:
        self.entries[outbox_id].status = "delivered"
        return True


def _sandbox_entry(outbox_id: int, sandbox_id: int) -> SimpleNamespace:
    return SimpleNamespace(
        outbox_id=outbox_id,
        task_type="sandbox",
        message_id=None,
        sandbox_id=sandbox_id,
        payload={"sandbox_id": sandbox_id},
        status="pending",
        attempts=0,
        last_error=None,
    )


async def test_dispatcher_publishes_sandbox_with_limits_and_chat_without(monkeypatch):
    stored_timeouts = {101: 1, 102: 300}  # 103 has no row
    entries = [
        _sandbox_entry(1, 101),
        _sandbox_entry(2, 102),
        _sandbox_entry(3, 103),
        SimpleNamespace(
            outbox_id=4,
            task_type="chat",
            message_id=10,
            sandbox_id=None,
            payload={"message_id": 10, "request_id": "req-1"},
            status="pending",
            attempts=0,
            last_error=None,
        ),
    ]
    repo = _FakeOutboxRepository(entries)

    class _FakeSandboxRepository:
        def __init__(self, _session):
            pass

        async def get_timeouts(self, sandbox_ids):
            return {i: stored_timeouts[i] for i in sandbox_ids if i in stored_timeouts}

    @asynccontextmanager
    async def fake_session_context():
        yield _FakeSession()

    calls = []

    def send_task(name, args, **options):
        calls.append((name, args, options))

    monkeypatch.setattr(tasks_module, "new_worker_session_context", fake_session_context)
    monkeypatch.setattr(tasks_module, "OutboxRepository", lambda _session: repo)
    monkeypatch.setattr(tasks_module, "SandboxRepository", _FakeSandboxRepository)
    monkeypatch.setattr(tasks_module.celery_app, "send_task", send_task)

    assert await tasks_module._process_outbox_async(limit=10) == 4

    sandbox_task = "app.workers.tasks.process_sandbox"
    assert calls == [
        (sandbox_task, [101], {"soft_time_limit": 61, "time_limit": 91}),
        (sandbox_task, [102], {"soft_time_limit": 360, "time_limit": 390}),
        # Missing row: safe maximum, the worker then finds nothing to run.
        (sandbox_task, [103], {"soft_time_limit": 360, "time_limit": 390}),
        # Chat keeps the global limits: no per-message override is sent.
        ("app.workers.tasks.process_chat_message", [10, "req-1"], {}),
    ]


def test_per_message_limits_reach_the_broker_message(monkeypatch):
    """The options are real Celery options: they land in the message
    headers the worker reads its time limits from."""
    published = {}

    def fake_publish(self, body, *args, **kwargs):
        published["headers"] = kwargs.get("headers")

    monkeypatch.setattr("kombu.messaging.Producer.publish", fake_publish)
    limits = sandbox_task_time_limits(1)
    celery_app.send_task(
        "app.workers.tasks.process_sandbox",
        args=[1],
        soft_time_limit=limits.soft_seconds,
        time_limit=limits.hard_seconds,
    )
    assert published["headers"]["timelimit"] == [91, 61]  # [hard, soft]

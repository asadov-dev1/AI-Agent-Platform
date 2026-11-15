"""Regression tests for the transactional-outbox dispatcher.

These exercise the orchestration in ``_process_outbox_async`` with a fake
session/repository so they run without a database or a live broker. The
real PostgreSQL round trip and terminal-failure side effects are covered
by tests/integration/test_outbox_dispatch.py.
"""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import yaml

from app.core.config import get_settings
from app.workers import tasks as tasks_module


class _FakeSession:
    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


class _FakeOutboxRepository:
    def __init__(self, entries: list[SimpleNamespace]) -> None:
        self.entries = {entry.outbox_id: entry for entry in entries}

    async def get_pending(self, limit: int = 100) -> list[SimpleNamespace]:
        return [
            entry
            for entry in self.entries.values()
            if entry.status == "pending"
        ][:limit]

    async def claim_pending(self, outbox_id: int):
        entry = self.entries[outbox_id]
        if entry.status != "pending":
            return None
        entry.status = "delivering"
        entry.attempts += 1
        return entry

    async def mark_delivered(self, outbox_id: int) -> bool:
        entry = self.entries[outbox_id]
        if entry.status != "delivering":
            return False
        entry.status = "delivered"
        entry.last_error = None
        return True

    async def mark_failed(
        self, outbox_id: int, error: str | None = None, *, terminal: bool = False
    ) -> bool:
        entry = self.entries[outbox_id]
        if entry.status != "delivering":
            return False
        entry.status = "failed" if terminal else "pending"
        entry.last_error = error
        return True


def _entry(**overrides) -> SimpleNamespace:
    values = {
        "outbox_id": 1,
        "task_type": "chat",
        "message_id": 10,
        "sandbox_id": None,
        "payload": {"message_id": 10, "request_id": "req-1"},
        "status": "pending",
        "attempts": 0,
        "last_error": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _install(monkeypatch, entries, send_task):
    session = _FakeSession()
    repo = _FakeOutboxRepository(entries)

    @asynccontextmanager
    async def fake_session_context():
        yield session

    monkeypatch.setattr(
        tasks_module, "new_worker_session_context", fake_session_context
    )
    monkeypatch.setattr(tasks_module, "OutboxRepository", lambda _session: repo)
    monkeypatch.setattr(tasks_module.celery_app, "send_task", send_task)
    return session, repo


async def test_pending_chat_entry_is_published_and_marked_delivered(monkeypatch):
    entry = _entry()
    calls = []
    session, _ = _install(
        monkeypatch,
        [entry],
        lambda name, args: calls.append((name, args)),
    )

    dispatched = await tasks_module._process_outbox_async(limit=10)

    assert dispatched == 1
    assert calls == [("app.workers.tasks.process_chat_message", [10, "req-1"])]
    assert entry.status == "delivered"
    assert entry.attempts == 1
    assert entry.last_error is None
    assert session.commits == 1


async def test_broker_failure_keeps_row_pending_then_retry_succeeds(monkeypatch):
    entry = _entry()

    def failing_send_task(name, args):
        raise RuntimeError("broker unreachable")

    session, _ = _install(monkeypatch, [entry], failing_send_task)

    dispatched = await tasks_module._process_outbox_async(limit=10)

    assert dispatched == 0
    assert entry.status == "pending"
    assert entry.attempts == 1
    assert "RuntimeError: broker unreachable" in entry.last_error
    assert session.commits == 1

    calls = []
    monkeypatch.setattr(
        tasks_module.celery_app,
        "send_task",
        lambda name, args: calls.append((name, args)),
    )

    dispatched = await tasks_module._process_outbox_async(limit=10)

    assert dispatched == 1
    assert entry.status == "delivered"
    assert entry.attempts == 2
    assert entry.last_error is None
    assert calls == [("app.workers.tasks.process_chat_message", [10, "req-1"])]


async def test_invalid_payload_is_terminal_and_never_published(monkeypatch):
    entry = _entry(payload={"message_id": 999})
    calls = []
    session, _ = _install(
        monkeypatch,
        [entry],
        lambda name, args: calls.append((name, args)),
    )
    target_failure = AsyncMock()
    monkeypatch.setattr(
        tasks_module, "_fail_terminal_outbox_target", target_failure
    )

    dispatched = await tasks_module._process_outbox_async(limit=10)

    assert dispatched == 0
    assert calls == []
    assert entry.status == "failed"
    assert entry.attempts == 1
    assert "does not match" in entry.last_error
    target_failure.assert_awaited_once()
    assert session.commits == 1


async def test_unsupported_task_type_is_terminal(monkeypatch):
    entry = _entry(task_type="mystery", payload={"message_id": 10})
    calls = []
    _install(monkeypatch, [entry], lambda name, args: calls.append((name, args)))
    target_failure = AsyncMock()
    monkeypatch.setattr(
        tasks_module, "_fail_terminal_outbox_target", target_failure
    )

    dispatched = await tasks_module._process_outbox_async(limit=10)

    assert dispatched == 0
    assert calls == []
    assert entry.status == "failed"
    assert "unsupported task_type" in entry.last_error
    target_failure.assert_awaited_once()


async def test_already_delivered_entry_is_not_republished(monkeypatch):
    entry = _entry(status="delivered", attempts=1)
    calls = []
    _install(monkeypatch, [entry], lambda name, args: calls.append((name, args)))

    dispatched = await tasks_module._process_outbox_async(limit=10)

    assert dispatched == 0
    assert calls == []
    assert entry.status == "delivered"
    assert entry.attempts == 1


def test_celery_beat_registers_the_outbox_poller():
    from app.workers.celery_app import celery_app

    schedule = celery_app.conf.beat_schedule["dispatch-outbox"]
    settings = get_settings()
    assert schedule["task"] == "app.workers.tasks.process_outbox"
    assert schedule["schedule"] == settings.outbox_poll_interval_seconds
    assert schedule["kwargs"] == {"limit": settings.outbox_batch_size}


def test_compose_runs_a_dedicated_beat_service():
    from pathlib import Path

    compose = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "docker-compose.yml").read_text()
    )
    services = compose["services"]
    assert "beat" in services

    beat_command = " ".join(services["beat"]["command"].split())
    assert "celery" in beat_command
    assert "beat" in beat_command
    assert "--schedule=" in beat_command

    # Beat must be its own process; no worker should also run the scheduler.
    for name in ("worker", "sandbox-worker", "api"):
        command = " ".join(str(services[name].get("command", "")).split())
        assert " beat" not in command

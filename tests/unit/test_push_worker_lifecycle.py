"""Push delivery from Celery tasks: the worker loop (run_async) must use a
loop-local NullPool session, never the API's pooled engine, and every
database operation must finish before asyncio.run() closes the loop."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.services import native_push, push_service
from app.workers import async_bridge


class FakeRepo:
    def __init__(self, devices, log):
        self.devices, self.log = devices, log

    async def push_targets(self, user_id, providers):
        self.log.append(("targets", user_id, providers))
        return self.devices

    async def clear_push(self, device):
        self.log.append(("clear", device.id))


class FakeSession:
    def __init__(self, log):
        self.log = log

    async def commit(self):
        await asyncio.sleep(0)  # a real await the closing loop would cancel
        self.log.append(("commit",))


def _device(i, provider="fcm", token="t"):
    return SimpleNamespace(id=i, push_provider=provider, push_token=token)


@pytest.fixture
def harness(monkeypatch):
    log: list = []
    state = SimpleNamespace(log=log, devices=[_device(1)], results={}, delay=0.0, loops=[])

    @asynccontextmanager
    async def worker_ctx():
        loop = asyncio.get_running_loop()
        state.loops.append(loop)
        log.append(("worker_open",))
        try:
            yield FakeSession(log)
        finally:
            assert not loop.is_closed()
            log.append(("worker_closed",))

    def pooled_factory():
        @asynccontextmanager
        async def ctx():
            log.append(("pooled_open",))
            yield FakeSession(log)
            log.append(("pooled_closed",))
        return ctx

    async def deliver(device, title, body, url, payload):
        if state.delay:
            await asyncio.sleep(state.delay)
        return state.results.get(device.id, native_push.OK)

    monkeypatch.setattr(push_service, "new_worker_session_context", worker_ctx)
    monkeypatch.setattr(push_service, "get_session_factory", pooled_factory)
    monkeypatch.setattr(push_service, "DeviceRepository", lambda s: FakeRepo(state.devices, log))
    monkeypatch.setattr(push_service, "_providers", lambda: ("fcm",))
    monkeypatch.setattr(push_service, "_deliver", deliver)
    return state


def _schedule():
    """What an after-commit hook does inside a task's coroutine."""
    task = asyncio.get_running_loop().create_task(push_service.dispatch(7, "t", "b", "/u"))
    push_service._tasks.add(task)
    task.add_done_callback(push_service._tasks.discard)


def test_worker_delivery_completes_on_loop_local_session(harness):
    async def body():
        _schedule()
        return "ok"

    assert async_bridge.run_async(body) == "ok"
    assert harness.log == [("worker_open",), ("targets", 7, ("fcm",)), ("commit",), ("worker_closed",)]
    assert not push_service._tasks


def test_worker_invalid_token_cleared_and_failure_kept(harness, caplog):
    harness.devices = [_device(1), _device(2), _device(3)]
    harness.results = {1: native_push.INVALID_TOKEN, 2: native_push.FAILED}

    async def body():
        _schedule()

    async_bridge.run_async(body)
    assert ("clear", 1) in harness.log and ("clear", 2) not in harness.log
    assert harness.log[-2:] == [("commit",), ("worker_closed",)]
    assert any(r.message == "push_failed" for r in caplog.records)


def test_task_failure_still_drains_push_before_retry(harness):
    """A task that raises (Celery then retries) must not strand its pushes."""
    async def body():
        _schedule()
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        async_bridge.run_async(body)
    assert harness.log[-2:] == [("commit",), ("worker_closed",)]


def test_drain_timeout_cancels_inside_live_loop_and_cleans_up(harness, monkeypatch, caplog):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "push_drain_timeout_seconds", 0.05)
    harness.delay = 10

    async def body():
        _schedule()

    async_bridge.run_async(body)
    assert ("commit",) not in harness.log  # abandoned, not half-committed
    assert harness.log[-1] == ("worker_closed",)  # session closed before loop teardown
    assert any(r.message == "push_send_abandoned" for r in caplog.records)
    assert not push_service._tasks


def test_each_task_gets_its_own_session(harness):
    async def body():
        _schedule()

    async_bridge.run_async(body)
    async_bridge.run_async(body)
    assert harness.log.count(("worker_open",)) == 2
    assert harness.log.count(("worker_closed",)) == 2
    assert harness.loops[0] is not harness.loops[1]
    assert ("pooled_open",) not in harness.log


def test_api_process_keeps_pooled_engine(harness):
    asyncio.run(push_service.dispatch(7, "t", "b", "/u"))
    assert harness.log[0] == ("pooled_open",)
    assert ("worker_open",) not in harness.log

"""The post-commit outbox dispatch hint (app/workers/queue.py).

It is an optimisation over the Beat poller, so its contract is about
failure: it must run the same process_outbox task on the control queue,
expire within one poll interval, never retry inside the request, and
never raise or block the request when the broker misbehaves.
"""
import time

import pytest

from app.core.config import get_settings
from app.workers import queue as queue_module


async def test_hint_publishes_process_outbox_on_control_queue(monkeypatch):
    sent = []
    monkeypatch.setattr(
        queue_module.celery_app, "send_task", lambda name, **kw: sent.append((name, kw))
    )
    assert await queue_module.request_outbox_dispatch() is True
    settings = get_settings()
    assert sent == [(
        "app.workers.tasks.process_outbox",
        {
            "kwargs": {"limit": settings.outbox_batch_size},
            "queue": settings.queue_control,
            "expires": settings.outbox_poll_interval_seconds,
            "retry": False,
        },
    )]


async def test_hint_swallows_broker_errors(monkeypatch):
    def boom(*_a, **_kw):
        raise ConnectionError("broker down")

    monkeypatch.setattr(queue_module.celery_app, "send_task", boom)
    assert await queue_module.request_outbox_dispatch() is False


async def test_hint_never_blocks_the_request_on_a_hung_broker(monkeypatch):
    monkeypatch.setattr(queue_module, "DISPATCH_HINT_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(queue_module.celery_app, "send_task", lambda *a, **kw: time.sleep(0.5))
    started = time.perf_counter()
    assert await queue_module.request_outbox_dispatch() is False
    assert time.perf_counter() - started < 0.3


@pytest.mark.parametrize("method", ["request_outbox_dispatch"])
def test_celery_task_queue_implements_protocol(method):
    from app.services.task_queue import TaskQueue

    assert hasattr(TaskQueue, method)
    assert hasattr(queue_module.CeleryTaskQueue, method)

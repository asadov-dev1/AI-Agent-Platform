"""Worker-side operations wiring: trace propagation, task metrics, liveness.

* Trace context rides in the Celery message headers (``traceparent``);
  ``task_prerun`` adopts it so every log line of the task carries the trace id
  of the request that caused it.
* Task outcome/duration metrics are observed in the worker process and served
  from WORKER_METRICS_PORT (0 = disabled).
* Each worker process refreshes ``ops:worker:<id>`` in Redis (TTL = 3x the
  heartbeat). That key is EPHEMERAL liveness data, never a source of truth:
  the ops dashboard reads it to show which workers/queues are alive, and a
  missing key simply means "not seen recently".
"""
import json
import os
import socket
import threading
import time

from celery.signals import (
    before_task_publish,
    task_failure,
    task_postrun,
    task_prerun,
    task_retry,
    worker_ready,
    worker_shutting_down,
)

from app.core.logging import get_logger
from app.core.metrics import CELERY_TASK_DURATION, CELERY_TASKS, OPS_REGISTRY
from app.core.tracing import current_traceparent, span_id_var, trace_id_var, parse_traceparent, new_span_id

logger = get_logger(__name__)

WORKER_KEY_PREFIX = "ops:worker:"
_state: dict = {}
_started: dict[str, tuple[float, object, object]] = {}
_stop = threading.Event()


@before_task_publish.connect
def _inject_trace(headers=None, **_):
    if headers is not None and "traceparent" not in headers:
        value = current_traceparent()
        if value:
            headers["traceparent"] = value


@task_prerun.connect
def _task_start(task_id=None, task=None, **_):
    parsed = parse_traceparent(getattr(task.request, "traceparent", None))
    t_token = trace_id_var.set(parsed[0] if parsed else "-")
    s_token = span_id_var.set(new_span_id() if parsed else "-")
    _started[task_id] = (time.perf_counter(), t_token, s_token)


@task_postrun.connect
def _task_end(task_id=None, task=None, state=None, **_):
    entry = _started.pop(task_id, None)
    name = getattr(task, "name", "unknown")
    outcome = (state or "UNKNOWN").lower()
    CELERY_TASKS.labels(name, outcome).inc()
    if entry:
        started, t_token, s_token = entry
        CELERY_TASK_DURATION.labels(name).observe(time.perf_counter() - started)
        try:
            span_id_var.reset(s_token)
            trace_id_var.reset(t_token)
        except ValueError:  # different context (threads pool edge); clear instead
            span_id_var.set("-")
            trace_id_var.set("-")


@task_failure.connect
def _task_failed(sender=None, **_):
    CELERY_TASKS.labels(getattr(sender, "name", "unknown"), "failure_event").inc()


@task_retry.connect
def _task_retried(sender=None, **_):
    CELERY_TASKS.labels(getattr(sender, "name", "unknown"), "retry").inc()


def worker_identity() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _heartbeat_loop(settings, queues: list[str]) -> None:
    import redis

    client = redis.Redis.from_url(settings.redis_url, socket_timeout=3, socket_connect_timeout=3)
    key = WORKER_KEY_PREFIX + worker_identity()
    ttl = max(10, int(settings.worker_heartbeat_interval_seconds * 3))
    started = time.time()
    while not _stop.is_set():
        try:
            client.set(
                key,
                json.dumps({"host": socket.gethostname(), "pid": os.getpid(), "queues": queues,
                            "started_at": started, "seen_at": time.time(),
                            "release": settings.effective_release_version}),
                ex=ttl,
            )
        except Exception as exc:  # Redis outage must not kill the worker
            logger.warning("worker_heartbeat_failed: %s", type(exc).__name__)
        _stop.wait(settings.worker_heartbeat_interval_seconds)
    try:
        client.delete(key)  # graceful shutdown: disappear immediately
    except Exception:
        pass


@worker_ready.connect
def _on_ready(sender=None, **_):
    from app.core.config import get_settings

    settings = get_settings()
    queues = []
    try:
        queues = sorted(q.name for q in sender.app.amqp.queues.consume_from.values())
    except Exception:
        pass
    if settings.worker_metrics_port:
        from prometheus_client import start_http_server

        start_http_server(settings.worker_metrics_port, addr=settings.worker_metrics_bind, registry=OPS_REGISTRY)
        logger.info("worker_metrics_listening", extra={"port": settings.worker_metrics_port})
    _stop.clear()
    thread = threading.Thread(target=_heartbeat_loop, args=(settings, queues), name="worker-heartbeat", daemon=True)
    thread.start()
    _state["thread"] = thread


@worker_shutting_down.connect
def _on_shutdown(**_):
    logger.info("worker_shutting_down")
    _stop.set()
    thread = _state.get("thread")
    if thread is not None:
        thread.join(timeout=5)

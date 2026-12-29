"""Phase 15: tracing, redaction, circuit breaker, query monitor."""
import json
import logging

import pytest

from app.core import tracing
from app.core.circuit_breaker import CLOSED, HALF_OPEN, OPEN, CircuitBreaker, CircuitOpenError
from app.core.logging import JSONFormatter
from app.core.redaction import REDACTED, redact_text, redact_value
from app.database.query_monitor import operation_of


def _format(message, **extra):
    record = logging.LogRecord("t", logging.INFO, __file__, 1, message, (), None)
    for k, v in extra.items():
        setattr(record, k, v)
    return json.loads(JSONFormatter().format(record))


def test_redacts_credentials_in_messages_and_extras():
    out = _format(
        "failed Bearer abcdefghijkl1234 postgresql+asyncpg://u:hunter2@db:5432/x password=swordfish",
        api_key="sk-live-abcdefghijklmnop", user_id=7, nested={"Authorization": "x", "ok": "fine"},
    )
    text = json.dumps(out)
    for secret in ("abcdefghijkl1234", "hunter2", "swordfish", "sk-live-abcdefghijklmnop"):
        assert secret not in text
    assert out["user_id"] == 7 and out["nested"]["ok"] == "fine" and out["nested"]["Authorization"] == REDACTED


def test_redacts_jwt_and_exception_text():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcd1234"
    assert jwt not in redact_text(f"token {jwt}")
    try:
        raise RuntimeError("connect redis://:pw@h/0 token=abc123def")
    except RuntimeError:
        import sys
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "boom", (), sys.exc_info())
        rendered = JSONFormatter().format(record)
    assert "abc123def" not in rendered and ":pw@" not in rendered


def test_redact_value_depth_bounded():
    deep = current = {}
    for _ in range(20):
        current["a"] = {}
        current = current["a"]
    assert redact_value(deep)  # terminates


def test_traceparent_parse_and_forge_resistance():
    ok = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
    assert tracing.parse_traceparent(ok) == ("a" * 32, "b" * 16)
    for bad in (None, "", "garbage", "00-" + "0" * 32 + "-" + "b" * 16 + "-01", ok + "\nINJECT", "01-" + "a" * 32 + "-" + "b" * 16 + "-01"):
        assert tracing.parse_traceparent(bad) is None
    assert tracing.safe_request_id("abc-12345") == "abc-12345"
    assert tracing.safe_request_id("x\n{\"level\":\"FATAL\"}") is None and tracing.safe_request_id("short") is None


def test_trace_context_stamps_logs_and_restores():
    ok = "00-" + "c" * 32 + "-" + "d" * 16 + "-01"
    assert _format("outside").get("trace_id") is None
    with tracing.trace_context(ok):
        entry = _format("inside")
        assert entry["trace_id"] == "c" * 32 and entry["span_id"] != "-"
        header = tracing.inject_headers()["traceparent"]
        assert header.startswith("00-" + "c" * 32 + "-")
    assert _format("after").get("trace_id") is None


def test_span_records_duration_and_redacts_attributes(caplog):
    caplog.set_level(logging.INFO, logger="trace")
    with tracing.trace_context(None):
        with tracing.span("unit.work", password="x", route="r") as attrs:
            attrs["rows"] = 3
        with pytest.raises(ValueError):
            with tracing.span("unit.fail"):
                raise ValueError("boom")
    spans = {r.span_name: r for r in caplog.records if r.getMessage() == "trace_span"}
    assert spans["unit.work"].attributes == {"password": REDACTED, "route": "r", "rows": 3}
    assert spans["unit.fail"].status == "error"


def test_circuit_breaker_lifecycle():
    now = [0.0]
    breaker = CircuitBreaker("unit-a", failure_threshold=3, reset_timeout=10, clock=lambda: now[0])
    for _ in range(2):
        breaker.before_call(); breaker.record_failure()
    assert breaker.state == CLOSED
    breaker.record_success()  # consecutive count resets
    for _ in range(3):
        breaker.before_call(); breaker.record_failure()
    assert breaker.state == OPEN
    with pytest.raises(CircuitOpenError) as exc:
        breaker.before_call()
    assert 0 < exc.value.retry_after <= 10
    now[0] = 11
    assert breaker.state == HALF_OPEN
    breaker.before_call()  # the single probe
    with pytest.raises(CircuitOpenError):
        breaker.before_call()  # second concurrent probe refused
    breaker.record_failure()  # failed probe re-opens
    assert breaker.state == OPEN
    now[0] = 22
    breaker.before_call(); breaker.record_success()
    assert breaker.state == CLOSED


def test_circuit_breaker_rejects_bad_config():
    with pytest.raises(ValueError):
        CircuitBreaker("bad", failure_threshold=0)


def test_operation_label_is_bounded():
    assert operation_of("  select 1") == "SELECT" and operation_of("WITH x AS (select 1) select 1") == "OTHER"
    assert operation_of("INSERT INTO t") == "INSERT"


async def test_query_monitor_does_not_mask_a_first_connect_error(monkeypatch):
    """The engine's dialect-initialization Connection has no usable ``info``.
    A handle_error hook must not raise in that window: doing so replaces the
    real DB error with NotImplementedError (which SQLAlchemy's dialect
    initialization catches) and leaves the next query raising a misleading
    ResourceClosedError."""
    from sqlalchemy import event
    from sqlalchemy import exc as sa_exc
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    from app.core.config import get_settings
    from app.database.query_monitor import install_query_monitor

    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    install_query_monitor(engine, 1000)
    dialect = engine.sync_engine.dialect
    monkeypatch.setattr(type(dialect), "is_disconnect", lambda self, e, conn, cursor: True)
    failed = False

    @event.listens_for(dialect, "do_execute")
    def fail_version_once(cursor, statement, parameters, context):
        nonlocal failed
        if "pg_catalog.version()" in statement and not failed:
            failed = True
            raise dialect.loaded_dbapi.InterfaceError("connection is closed")

    try:
        with pytest.raises(sa_exc.DBAPIError) as exc_info:
            async with engine.connect():
                pass
        assert not isinstance(exc_info.value, sa_exc.ResourceClosedError)
        assert "pg_catalog.version()" in str(exc_info.value)
        assert isinstance(exc_info.value.orig, dialect.loaded_dbapi.InterfaceError)
    finally:
        event.remove(dialect, "do_execute", fail_version_once)
        await engine.dispose()


async def test_openrouter_circuit_opens_after_provider_failures_and_ignores_4xx(monkeypatch):
    from app.clients.llm.exceptions import ProviderCircuitOpenError, ProviderError, ProviderRateLimitError
    from app.clients.llm.openrouter_client import OpenRouterClient
    from app.core.circuit_breaker import reset_breakers_for_tests
    from app.core.config import get_settings

    reset_breakers_for_tests()
    settings = get_settings()
    client = OpenRouterClient(settings)
    calls = {"n": 0}

    async def failing(self, payload):
        calls["n"] += 1
        raise ProviderError("down")

    monkeypatch.setattr(OpenRouterClient, "_post", failing)
    for _ in range(settings.circuit_failure_threshold):
        with pytest.raises(ProviderError):
            await client._call({})
    with pytest.raises(ProviderCircuitOpenError) as exc:
        await client._call({})
    assert isinstance(exc.value, ProviderRateLimitError)  # existing retry policies apply
    assert calls["n"] == settings.circuit_failure_threshold  # open circuit made no call

    reset_breakers_for_tests()
    client = OpenRouterClient(settings)

    async def bad_request(self, payload):
        err = ProviderError("bad")
        err.upstream_status = 400
        raise err

    monkeypatch.setattr(OpenRouterClient, "_post", bad_request)
    for _ in range(settings.circuit_failure_threshold + 3):
        with pytest.raises(ProviderError):
            await client._call({})  # caller errors never trip the breaker
    reset_breakers_for_tests()


async def test_request_correlation_headers(client):
    tp = "00-" + "e" * 32 + "-" + "f" * 16 + "-01"
    ok = await client.get("/health", headers={"traceparent": tp, "X-Request-ID": "req-abcdef12"})
    assert ok.headers["X-Trace-ID"] == "e" * 32 and ok.headers["X-Request-ID"] == "req-abcdef12"
    forged = await client.get("/health", headers={"X-Request-ID": "bad id\r\ninject", "traceparent": "junk"})
    assert forged.headers["X-Request-ID"] != "bad id" and len(forged.headers["X-Trace-ID"]) == 32


# ----- worker-side wiring -------------------------------------------------------------
def test_trace_context_propagates_through_celery_headers():
    from types import SimpleNamespace

    from app.workers import worker_ops

    ok = "00-" + "a1" * 16 + "-" + "b2" * 8 + "-01"
    headers: dict = {}
    with tracing.trace_context(ok):
        worker_ops._inject_trace(headers=headers)
    assert headers["traceparent"].startswith("00-" + "a1" * 16 + "-")
    explicit = {"traceparent": ok}
    worker_ops._inject_trace(headers=explicit)  # never overrides an explicit header (outbox)
    assert explicit["traceparent"] == ok

    task = SimpleNamespace(request=SimpleNamespace(traceparent=ok), name="t.unit")
    worker_ops._task_start(task_id="tid-1", task=task)
    assert tracing.trace_id_var.get() == "a1" * 16
    worker_ops._task_end(task_id="tid-1", task=task, state="SUCCESS")
    assert tracing.trace_id_var.get() == "-"  # context cleaned up: no bleed into the next task
    forged = SimpleNamespace(request=SimpleNamespace(traceparent="junk"), name="t.unit")
    worker_ops._task_start(task_id="tid-2", task=forged)
    assert tracing.trace_id_var.get() == "-"
    worker_ops._task_end(task_id="tid-2", task=forged, state="SUCCESS")


async def test_worker_heartbeat_is_visible_to_the_collector():
    import threading

    from redis.asyncio import Redis

    from app.core.config import get_settings
    from app.services import ops_collector
    from app.workers import worker_ops

    settings = get_settings()
    worker_ops._stop.clear()
    thread = threading.Thread(target=worker_ops._heartbeat_loop, args=(settings, ["chat", "control"]), daemon=True)
    thread.start()
    client = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        found = {}
        for _ in range(50):
            found = await ops_collector.workers(client)
            if found["count"]:
                break
            import asyncio
            await asyncio.sleep(0.1)
        assert found["count"] >= 1 and found["by_queue"].get("control", 0) >= 1
        worker_ops._stop.set()
        thread.join(timeout=5)
        assert (await ops_collector.workers(client))["count"] == 0  # graceful stop removes the key at once
    finally:
        worker_ops._stop.clear()
        await client.aclose()


def test_queue_routing_follows_settings_and_defaults_to_legacy_single_queue():
    import json
    import os
    import subprocess
    import sys

    code = ("import json;from app.workers.celery_app import celery_app as c;"
            "print(json.dumps({'routes':c.conf.task_routes,'beat':{k:v['options']['queue'] for k,v in c.conf.beat_schedule.items()}}))")

    def routing(**env):
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, **env}, check=True).stdout
        return json.loads(out.strip().splitlines()[-1])

    default = routing()
    assert set(default["beat"].values()) <= {"chat", "sandbox"} and "evaluate-alerts" in default["beat"]
    assert default["routes"]["app.workers.tasks.process_job"]["queue"] == "chat"
    split = routing(QUEUE_CONTROL="control", QUEUE_JOBS="jobs", QUEUE_BILLING="billing")
    assert split["beat"]["dispatch-outbox"] == "control" and split["beat"]["evaluate-alerts"] == "control"
    assert split["beat"]["retry-billing-events"] == "billing" and split["beat"]["reap-orphan-sandboxes"] == "sandbox"
    assert split["routes"]["app.workers.tasks.process_job"]["queue"] == "jobs"

"""Operational state collection: one place that reads the platform's
health indicators, used by the admin ops API, the Prometheus scrape and the
alert evaluator so all three always agree.

Durable facts come from PostgreSQL (executions, outbox, jobs, sandboxes,
browser actions, billing events/payments). Redis supplies only EPHEMERAL
signals (broker queue depth, worker liveness keys, memory) and is never
treated as a source of truth. Each section is collected independently: one
failing dependency yields an ``{"error": ...}`` section instead of failing the
whole snapshot, which is exactly when an operator needs the rest of it.

Nothing here returns user content or identifiers -- counts, ages, ratios.
"""
import json
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.circuit_breaker import all_breakers
from app.core.config import Settings
from app.core.logging import get_logger
from app.domain.billing.models import BillingEvent, Payment
from app.domain.browser.models import BrowserAction
from app.domain.conversations.models import Execution, Outbox
from app.domain.jobs.models import BackgroundJob
from app.domain.sandbox.models import Sandbox

logger = get_logger(__name__)

WORKER_KEY_PREFIX = "ops:worker:"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def configured_queues(settings: Settings) -> list[str]:
    return sorted({"chat", "sandbox", settings.queue_control, settings.queue_jobs, settings.queue_billing})


async def _section(name: str, coro, session: AsyncSession | None = None) -> dict:
    try:
        if session is None:
            return await coro
        # Savepoint: a failing statement must not poison the shared
        # transaction for the sections collected after it.
        async with session.begin_nested():
            return await coro
    except Exception as exc:  # never let one dependency hide the others
        logger.warning("ops_collect_failed", extra={"section": name, "error_type": type(exc).__name__})
        return {"error": type(exc).__name__}


# ----- PostgreSQL ------------------------------------------------------------
async def database(session: AsyncSession) -> dict:
    row = (await session.execute(text("""
        SELECT
          (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()) AS connections,
          (SELECT setting::int FROM pg_settings WHERE name = 'max_connections') AS max_connections,
          (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND state = 'active') AS active,
          (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND state = 'idle in transaction') AS idle_in_tx,
          (SELECT coalesce(max(extract(epoch FROM now() - xact_start)), 0) FROM pg_stat_activity
             WHERE datname = current_database() AND state <> 'idle' AND pid <> pg_backend_pid()) AS longest_tx_seconds,
          pg_database_size(current_database()) AS size_bytes,
          (SELECT CASE WHEN blks_hit + blks_read = 0 THEN 1 ELSE blks_hit::float / (blks_hit + blks_read) END
             FROM pg_stat_database WHERE datname = current_database()) AS cache_hit_ratio,
          (SELECT coalesce(sum(deadlocks), 0) FROM pg_stat_database WHERE datname = current_database()) AS deadlocks
    """))).mappings().one()
    data = {k: (float(v) if k in {"longest_tx_seconds", "cache_hit_ratio"} else int(v or 0)) for k, v in row.items()}
    data["connection_ratio"] = round(data["connections"] / data["max_connections"], 4) if data["max_connections"] else 0.0
    return data


async def database_pool() -> dict:
    """API-process connection pool (workers use NullPool and have none)."""
    from app.database.session import get_engine

    engine = get_engine()
    pool = getattr(engine, "pool", None) if engine is not None else None
    if pool is None or not hasattr(pool, "checkedout"):
        return {"available": False}
    size, overflow, out = pool.size(), pool.overflow(), pool.checkedout()
    capacity = size + max(overflow, 0) if overflow >= 0 else size
    return {"available": True, "size": size, "checked_out": out, "overflow": overflow,
            "checked_in": pool.checkedin(), "utilization": round(out / capacity, 4) if capacity else 0.0}


# ----- Redis -----------------------------------------------------------------
async def redis_info(redis) -> dict:
    started = time.perf_counter()
    await redis.ping()
    latency = time.perf_counter() - started
    info = await redis.info()
    maxmemory = int(info.get("maxmemory", 0))
    used = int(info.get("used_memory", 0))
    return {
        "ping_ms": round(latency * 1000, 2), "used_memory_bytes": used, "maxmemory_bytes": maxmemory,
        "memory_ratio": round(used / maxmemory, 4) if maxmemory else 0.0,
        "connected_clients": int(info.get("connected_clients", 0)),
        "evicted_keys": int(info.get("evicted_keys", 0)),
        "rejected_connections": int(info.get("rejected_connections", 0)),
    }


async def queues(broker, settings: Settings) -> dict:
    depths = {}
    for name in configured_queues(settings):
        depths[name] = int(await broker.llen(name))
    return {"depths": depths, "total": sum(depths.values())}


async def sandbox_reaper(redis) -> dict:
    """Last orphan-reaper pass, as recorded by the sandbox worker (ephemeral)."""
    from app.workers.sandbox_reaper import REAPER_STATUS_KEY

    raw = await redis.get(REAPER_STATUS_KEY)
    if not raw:
        return {"reported": False}
    data = json.loads(raw)
    now = time.time()
    ok = data.get("last_ok_at")
    return {"reported": True, "last_run_age_seconds": round(now - float(data["last_run_at"]), 1),
            "last_ok_age_seconds": None if ok is None else round(now - float(ok), 1),
            "consecutive_error_passes": int(data.get("consecutive_error_passes", 0)),
            "last_report": data.get("last_report", {})}


async def workers(redis) -> dict:
    """Live worker processes, from their self-reported Redis heartbeat."""
    found = []
    async for key in redis.scan_iter(match=WORKER_KEY_PREFIX + "*", count=100):
        raw = await redis.get(key)
        if not raw:
            continue
        try:
            found.append(json.loads(raw))
        except ValueError:
            continue
    by_queue: dict[str, int] = {}
    for w in found:
        for q in w.get("queues", []):
            by_queue[q] = by_queue.get(q, 0) + 1
    return {"count": len(found), "by_queue": by_queue,
            "processes": [{"host": w.get("host"), "queues": w.get("queues", []), "release": w.get("release"),
                           "uptime_seconds": int(time.time() - w.get("started_at", time.time()))} for w in found]}


# ----- application state (PostgreSQL) ---------------------------------------------
async def _counts(session, model_status_col, model_pk, extra_where=()):
    stmt = select(model_status_col, func.count(model_pk)).group_by(model_status_col)
    for clause in extra_where:
        stmt = stmt.where(clause)
    return {k: int(v) for k, v in (await session.execute(stmt)).all()}


async def executions(session: AsyncSession, window: timedelta = timedelta(minutes=15)) -> dict:
    since = _utcnow() - window
    recent = await _counts(session, Execution.status, Execution.id, (Execution.created_at >= since,))
    total = sum(recent.values())
    failed = recent.get("failed", 0)
    return {
        "open": await _counts(session, Execution.status, Execution.id, (Execution.status.in_(("pending", "running")),)),
        "recent_window_seconds": int(window.total_seconds()), "recent": recent,
        "recent_failure_ratio": round(failed / total, 4) if total else 0.0, "recent_total": total,
    }


async def outbox(session: AsyncSession) -> dict:
    by_status = await _counts(session, Outbox.status, Outbox.outbox_id)
    oldest = (await session.execute(
        select(func.extract("epoch", func.now() - func.min(Outbox.created_at))).where(Outbox.status == "pending")
    )).scalar_one()
    return {"by_status": by_status, "oldest_pending_age_seconds": float(oldest or 0)}


async def jobs(session: AsyncSession, window: timedelta = timedelta(minutes=15)) -> dict:
    since = _utcnow() - window
    by_status = await _counts(session, BackgroundJob.status, BackgroundJob.id)
    failed_recent = (await session.execute(
        select(func.count(BackgroundJob.id)).where(BackgroundJob.status == "failed", BackgroundJob.created_at >= since)
    )).scalar_one()
    return {"by_status": by_status, "failed_recent": int(failed_recent), "recent_window_seconds": int(window.total_seconds())}


async def sandbox(session: AsyncSession, window: timedelta = timedelta(minutes=15)) -> dict:
    since = _utcnow() - window
    recent = await _counts(session, Sandbox.status, Sandbox.id, (Sandbox.created_at >= since,))
    queued_age = (await session.execute(
        select(func.extract("epoch", func.now() - func.min(Sandbox.created_at))).where(Sandbox.status == "queued")
    )).scalar_one()
    return {"recent": recent, "failed_recent": recent.get("failed", 0) + recent.get("timed_out", 0),
            "oldest_queued_age_seconds": float(queued_age or 0),
            "active": await _counts(session, Sandbox.status, Sandbox.id, (Sandbox.status.in_(("starting", "running")),))}


async def browser(session: AsyncSession, window: timedelta = timedelta(minutes=15)) -> dict:
    since = _utcnow() - window
    recent = await _counts(session, BrowserAction.status, BrowserAction.id, (BrowserAction.created_at >= since,))
    bad = recent.get("failed", 0) + recent.get("timed_out", 0)
    return {"recent": recent, "failed_recent": bad}


async def billing(session: AsyncSession, window: timedelta = timedelta(hours=1)) -> dict:
    since = _utcnow() - window
    events = await _counts(session, BillingEvent.status, BillingEvent.id)
    payments = await _counts(session, Payment.status, Payment.id, (Payment.created_at >= since,))
    return {"webhook_events": events, "webhook_failed": events.get("failed", 0), "webhook_dead": events.get("dead", 0),
            "payments_recent": payments, "payments_failed_recent": payments.get("failed", 0),
            "recent_window_seconds": int(window.total_seconds())}


def resources(settings: Settings) -> dict:
    """Disk headroom of the volumes this process can see."""
    out = {}
    for name, path in (("file_storage", settings.file_storage_root), ("sandbox_workspace", settings.sandbox_workspace_root)):
        try:
            usage = shutil.disk_usage(path if Path(path).exists() else "/")
            out[name] = {"total_bytes": usage.total, "used_ratio": round(usage.used / usage.total, 4) if usage.total else 0.0}
        except OSError:
            out[name] = {"error": "unavailable"}
    return out


def backup_status(settings: Settings) -> dict:
    """Reads the status record written by scripts/backup.sh. Absent file means
    "not configured here", reported as such -- never as healthy."""
    path = getattr(settings, "backup_status_file", "")
    if not path:
        return {"configured": False}
    try:
        data = json.loads(Path(path).read_text())
        age = time.time() - float(data["completed_at_epoch"])
        return {"configured": True, "last_success_age_seconds": round(age, 1), "verified": bool(data.get("verified")),
                "encrypted": bool(data.get("encrypted")), "artifacts": int(data.get("artifacts", 0))}
    except (OSError, ValueError, KeyError):
        return {"configured": True, "error": "status file unreadable"}


async def snapshot(session: AsyncSession, redis, broker, settings: Settings) -> dict:
    """Full operational snapshot. ``redis``/``broker`` may be None (then those
    sections report an error rather than being silently omitted)."""
    async def missing():
        raise RuntimeError("no client")

    return {
        "generated_at": _utcnow().isoformat(),
        "release": {"version": settings.effective_release_version, "commit": settings.effective_release_commit[:12],
                    "environment": settings.environment},
        "database": await _section("database", database(session), session),
        "database_pool": await _section("database_pool", database_pool()),
        "redis": await _section("redis", redis_info(redis) if redis else missing()),
        "queues": await _section("queues", queues(broker, settings) if broker else missing()),
        "workers": await _section("workers", workers(redis) if redis else missing()),
        "executions": await _section("executions", executions(session), session),
        "outbox": await _section("outbox", outbox(session), session),
        "jobs": await _section("jobs", jobs(session), session),
        "sandbox": await _section("sandbox", sandbox(session), session),
        "sandbox_reaper": await _section("sandbox_reaper", sandbox_reaper(redis) if redis else missing()),
        "browser": await _section("browser", browser(session), session),
        "billing": await _section("billing", billing(session), session),
        "resources": resources(settings),
        "backup": backup_status(settings),
        "circuits": all_breakers(),
    }


# ----- database advice (indexes / query performance) --------------------------------
_MISSING_FK_INDEX = """
SELECT c.conrelid::regclass::text AS table_name, c.conname AS constraint_name, a.attname AS column_name
FROM pg_constraint c
JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
WHERE c.contype = 'f' AND array_length(c.conkey, 1) = 1 AND c.connamespace = 'public'::regnamespace
  AND NOT EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid = c.conrelid AND i.indkey[0] = c.conkey[1])
ORDER BY 1, 2 LIMIT 50
"""
_UNUSED_INDEXES = """
SELECT s.relname AS table_name, s.indexrelname AS index_name, pg_relation_size(s.indexrelid) AS size_bytes
FROM pg_stat_user_indexes s JOIN pg_index i ON i.indexrelid = s.indexrelid
WHERE s.idx_scan = 0 AND NOT i.indisunique AND NOT i.indisprimary AND pg_relation_size(s.indexrelid) > 1048576
ORDER BY size_bytes DESC LIMIT 25
"""
_BLOAT = """
SELECT relname AS table_name, n_live_tup AS live, n_dead_tup AS dead,
       round(n_dead_tup::numeric / greatest(n_live_tup + n_dead_tup, 1), 3) AS dead_ratio
FROM pg_stat_user_tables WHERE n_dead_tup > 1000 AND n_dead_tup::float / greatest(n_live_tup + n_dead_tup, 1) > 0.2
ORDER BY n_dead_tup DESC LIMIT 25
"""
_SEQ_SCANS = """
SELECT relname AS table_name, seq_scan, idx_scan, n_live_tup AS rows
FROM pg_stat_user_tables WHERE n_live_tup > 10000 AND seq_scan > 100 AND seq_scan > 5 * coalesce(idx_scan, 0)
ORDER BY seq_scan DESC LIMIT 25
"""
_STATEMENTS = """
SELECT left(query, 400) AS query, calls, round(mean_exec_time::numeric, 2) AS mean_ms,
       round(total_exec_time::numeric, 1) AS total_ms, rows
FROM pg_stat_statements WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
ORDER BY total_exec_time DESC LIMIT :limit
"""


async def database_advice(session: AsyncSession, statements_limit: int = 15) -> dict:
    """Index and query-performance findings straight from PostgreSQL's own
    statistics. ``pg_stat_statements`` (normalised, parameter-free statement
    text) is optional: absent => ``statements.available = false`` with the
    enabling hint, never an error."""
    async def rows(sql: str, **params) -> list[dict]:
        return [{k: (float(v) if hasattr(v, "quantize") else v) for k, v in r.items()}
                for r in (await session.execute(text(sql), params)).mappings()]

    advice = {
        "foreign_keys_without_index": await rows(_MISSING_FK_INDEX),
        "unused_indexes": await rows(_UNUSED_INDEXES),
        "dead_tuple_bloat": await rows(_BLOAT),
        "sequential_scan_heavy_tables": await rows(_SEQ_SCANS),
    }
    try:
        async with session.begin_nested():
            advice["statements"] = {"available": True, "top_by_total_time": await rows(_STATEMENTS, limit=statements_limit)}
    except Exception:
        advice["statements"] = {"available": False, "hint": (
            "Enable with postgres -c shared_preload_libraries=pg_stat_statements and "
            "CREATE EXTENSION pg_stat_statements (see docs/OPERATIONS.md)")}
    return advice

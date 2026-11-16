"""Scrape-time gauges derived from the operational snapshot.

Registered per scrape on a throwaway registry (same pattern as the existing
state gauges in app/api/routes/prometheus.py), so every API replica reports
identical values straight from PostgreSQL/Redis, with no per-process drift.
Missing/failed snapshot sections simply emit no sample for that gauge --
combined with ``aiagent_ops_section_up`` that distinguishes "zero" from
"could not measure".
"""
from decimal import Decimal

from prometheus_client import CollectorRegistry, Gauge
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.domain.ops.models import OpsAlertEvent


def _g(registry, name, doc, labels=()):
    return Gauge(name, doc, list(labels), registry=registry)


async def register_ops_gauges(registry: CollectorRegistry, snap: dict, session: AsyncSession, settings: Settings) -> None:
    up = _g(registry, "aiagent_ops_section_up", "1 if the snapshot section could be collected", ["section"])
    for name, section in snap.items():
        if isinstance(section, dict) and name not in ("release",):
            up.labels(name).set(0 if "error" in section else 1)

    db = snap.get("database", {})
    if "error" not in db:
        _g(registry, "aiagent_db_connections", "Open connections to the application database").set(db["connections"])
        _g(registry, "aiagent_db_connections_max", "PostgreSQL max_connections").set(db["max_connections"])
        _g(registry, "aiagent_db_connections_idle_in_transaction", "Connections idle in transaction").set(db["idle_in_tx"])
        _g(registry, "aiagent_db_longest_transaction_seconds", "Longest running statement/transaction").set(db["longest_tx_seconds"])
        _g(registry, "aiagent_db_size_bytes", "Database size").set(db["size_bytes"])
        _g(registry, "aiagent_db_cache_hit_ratio", "Buffer cache hit ratio").set(db["cache_hit_ratio"])
        _g(registry, "aiagent_db_deadlocks", "Cumulative deadlocks").set(db["deadlocks"])
    pool = snap.get("database_pool", {})
    if pool.get("available"):
        _g(registry, "aiagent_db_pool_size", "API pool size").set(pool["size"])
        _g(registry, "aiagent_db_pool_checked_out", "API pool connections in use").set(pool["checked_out"])
        _g(registry, "aiagent_db_pool_utilization", "API pool in-use / capacity").set(pool["utilization"])

    redis = snap.get("redis", {})
    if "error" not in redis:
        _g(registry, "aiagent_redis_ping_seconds", "Redis round trip").set(redis["ping_ms"] / 1000)
        _g(registry, "aiagent_redis_memory_ratio", "Redis used/maxmemory (0 if unbounded)").set(redis["memory_ratio"])
        _g(registry, "aiagent_redis_used_memory_bytes", "Redis memory").set(redis["used_memory_bytes"])
        _g(registry, "aiagent_redis_connected_clients", "Redis clients").set(redis["connected_clients"])
        _g(registry, "aiagent_redis_evicted_keys", "Redis evicted keys (must stay 0: noeviction)").set(redis["evicted_keys"])

    queues = snap.get("queues", {})
    if "error" not in queues:
        depth = _g(registry, "aiagent_queue_depth", "Tasks waiting in a Celery queue", ["queue"])
        for q, d in queues["depths"].items():
            depth.labels(q).set(d)
    workers = snap.get("workers", {})
    if "error" not in workers:
        alive = _g(registry, "aiagent_workers_alive", "Live worker processes consuming a queue", ["queue"])
        from app.services.ops_collector import configured_queues

        for q in configured_queues(settings):
            alive.labels(q).set(workers["by_queue"].get(q, 0))

    for key, section, label in (("sandbox", "recent", "aiagent_sandbox_runs_recent"), ("browser", "recent", "aiagent_browser_actions_recent")):
        data = snap.get(key, {})
        if "error" not in data:
            gauge = _g(registry, label, f"{key} outcomes in the last 15 minutes", ["status"])
            for status, n in data[section].items():
                gauge.labels(status).set(n)
    sandbox = snap.get("sandbox", {})
    if "error" not in sandbox:
        _g(registry, "aiagent_sandbox_oldest_queued_age_seconds", "Oldest queued sandbox run").set(sandbox["oldest_queued_age_seconds"])

    billing = snap.get("billing", {})
    if "error" not in billing:
        events = _g(registry, "aiagent_billing_webhook_events", "Billing webhook events by status", ["status"])
        for status, n in billing["webhook_events"].items():
            events.labels(status).set(n)
        pay = _g(registry, "aiagent_billing_payments_recent", "Payments in the last hour by status", ["status"])
        for status, n in billing["payments_recent"].items():
            pay.labels(status).set(n)

    volumes = _g(registry, "aiagent_volume_used_ratio", "Used share of a storage volume", ["volume"])
    for name, info in (snap.get("resources") or {}).items():
        if "used_ratio" in info:
            volumes.labels(name).set(info["used_ratio"])

    backup = snap.get("backup", {})
    if backup.get("configured") and "last_success_age_seconds" in backup:
        _g(registry, "aiagent_backup_last_success_age_seconds", "Age of the last successful backup").set(backup["last_success_age_seconds"])
        _g(registry, "aiagent_backup_verified", "1 if the last backup was integrity-verified").set(1 if backup["verified"] else 0)
        _g(registry, "aiagent_backup_encrypted", "1 if the last backup was encrypted").set(1 if backup["encrypted"] else 0)

    # Cost visibility (provider spend).
    from app.services.cost_service import CostService, month_start
    from datetime import datetime, timezone

    cost = CostService(session)
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    _g(registry, "aiagent_provider_cost_usd_today", "Provider cost today (UTC)").set(float(await cost.total(today)))
    _g(registry, "aiagent_provider_cost_usd_month", "Provider cost month-to-date (UTC)").set(float(await cost.total(month_start())))

    firing = _g(registry, "aiagent_alerts_firing", "Open alert incidents by severity", ["severity"])
    for severity, n in (await session.execute(
            select(OpsAlertEvent.severity, func.count(OpsAlertEvent.id)).where(OpsAlertEvent.status == "firing")
            .group_by(OpsAlertEvent.severity))).all():
        firing.labels(severity).set(n)

    from app.services.audit_integrity_service import AuditIntegrityService

    audit = await AuditIntegrityService(session, settings).stats()
    _g(registry, "aiagent_audit_unsealed_rows", "Audit rows not yet covered by a seal").set(audit["unsealed_rows"])
    release = _g(registry, "aiagent_release_info", "Deployed release", ["version", "commit"])
    release.labels(settings.effective_release_version[:32], settings.effective_release_commit[:12]).set(1)

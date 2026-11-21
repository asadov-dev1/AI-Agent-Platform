"""Alert rule catalog: WHAT is measured and its default threshold.

Operators change thresholds/severity/enablement at runtime through
``ops_alert_rules`` (admin API); the catalog below is the single list of
rules that exist. A rule's evaluator returns the CURRENT findings; the
alerting service turns them into incidents (open/update/resolve).

Evaluators over the shared snapshot are pure functions -- no I/O -- so they
are trivially testable. Budget/security/audit rules need the database and
are async.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Awaitable, Callable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.domain.audit.models import AuditLog


@dataclass
class Finding:
    subject: str            # "" for global conditions; "queue:chat", "user:7", ...
    value: Decimal
    summary: str
    details: dict = field(default_factory=dict)


@dataclass(frozen=True)
class RuleDef:
    key: str
    title: str
    description: str
    unit: str
    threshold: Decimal
    severity: str
    category: str
    snapshot_eval: Callable[[dict, Decimal, Settings], list[Finding]] | None = None
    db_eval: Callable[[AsyncSession, Settings, Decimal], Awaitable[list[Finding]]] | None = None


def _num(snapshot: dict, *path, default=None):
    node = snapshot
    for part in path:
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def _ok(section: dict) -> bool:
    return isinstance(section, dict) and "error" not in section


# ----- snapshot rules ---------------------------------------------------------------
def outbox_backlog(snap, threshold, _s):
    age = _num(snap, "outbox", "oldest_pending_age_seconds")
    if age is not None and age > threshold:
        return [Finding("", Decimal(str(age)), f"Oldest undispatched outbox row is {int(age)}s old (Beat or broker down?)")]
    return []


def queue_backlog(snap, threshold, _s):
    return [Finding(f"queue:{q}", Decimal(d), f"Queue '{q}' has {d} waiting tasks")
            for q, d in (_num(snap, "queues", "depths", default={}) or {}).items() if d > threshold]


def workers_missing(snap, threshold, settings):
    if not _ok(snap.get("workers", {})):
        return []
    from app.services.ops_collector import configured_queues

    live = snap["workers"].get("by_queue", {})
    return [Finding(f"queue:{q}", Decimal(live.get(q, 0)), f"Only {live.get(q, 0)} live worker(s) consume queue '{q}'")
            for q in configured_queues(settings) if live.get(q, 0) < threshold]


def executions_pending(snap, threshold, _s):
    pending = _num(snap, "executions", "open", "pending", default=0) or 0
    return [Finding("", Decimal(pending), f"{pending} executions are waiting to start")] if pending > threshold else []


def execution_failure_ratio(snap, threshold, _s):
    total = _num(snap, "executions", "recent_total", default=0) or 0
    ratio = _num(snap, "executions", "recent_failure_ratio", default=0) or 0
    if total >= 10 and ratio > threshold:
        return [Finding("", Decimal(str(ratio)), f"{ratio:.0%} of the last {total} executions failed")]
    return []


def jobs_failing(snap, threshold, _s):
    failed = _num(snap, "jobs", "failed_recent", default=0) or 0
    return [Finding("", Decimal(failed), f"{failed} background jobs failed recently")] if failed > threshold else []


def db_connections(snap, threshold, _s):
    ratio = _num(snap, "database", "connection_ratio")
    if ratio is not None and ratio > threshold:
        c, m = snap["database"]["connections"], snap["database"]["max_connections"]
        return [Finding("", Decimal(str(ratio)), f"PostgreSQL connections at {c}/{m} ({ratio:.0%})")]
    return []


def db_long_transaction(snap, threshold, _s):
    seconds = _num(snap, "database", "longest_tx_seconds")
    if seconds is not None and seconds > threshold:
        return [Finding("", Decimal(str(round(seconds, 1))), f"A database transaction/query has run for {int(seconds)}s")]
    return []


def redis_memory(snap, threshold, _s):
    ratio = _num(snap, "redis", "memory_ratio")
    if ratio is not None and ratio > threshold:
        return [Finding("", Decimal(str(ratio)), f"Redis memory at {ratio:.0%} of maxmemory")]
    return []


def dependency_down(snap, _threshold, _s):
    return [Finding(f"dep:{name}", Decimal(1), f"Dependency '{name}' could not be queried ({snap[name]['error']})")
            for name in ("database", "redis", "queues") if isinstance(snap.get(name), dict) and "error" in snap[name]]


def disk_usage(snap, threshold, _s):
    out = []
    for name, info in (snap.get("resources") or {}).items():
        ratio = info.get("used_ratio")
        if ratio is not None and ratio > threshold:
            out.append(Finding(f"volume:{name}", Decimal(str(ratio)), f"Volume '{name}' is {ratio:.0%} full"))
    return out


def sandbox_failures(snap, threshold, _s):
    failed = _num(snap, "sandbox", "failed_recent", default=0) or 0
    return [Finding("", Decimal(failed), f"{failed} sandbox runs failed or timed out recently")] if failed > threshold else []


def sandbox_queue_age(snap, threshold, _s):
    age = _num(snap, "sandbox", "oldest_queued_age_seconds", default=0) or 0
    return [Finding("", Decimal(str(age)), f"A sandbox run has been queued for {int(age)}s")] if age > threshold else []


def browser_failures(snap, threshold, _s):
    failed = _num(snap, "browser", "failed_recent", default=0) or 0
    return [Finding("", Decimal(failed), f"{failed} browser actions failed or timed out recently")] if failed > threshold else []


def payment_failures(snap, threshold, _s):
    failed = _num(snap, "billing", "payments_failed_recent", default=0) or 0
    return [Finding("", Decimal(failed), f"{failed} payments failed in the last hour")] if failed > threshold else []


def webhook_failures(snap, threshold, _s):
    bad = (_num(snap, "billing", "webhook_failed", default=0) or 0) + (_num(snap, "billing", "webhook_dead", default=0) or 0)
    return [Finding("", Decimal(bad), f"{bad} billing webhook events are failed/dead and need attention")] if bad > threshold else []


def circuit_open(snap, _threshold, _s):
    return [Finding(f"circuit:{c['name']}", Decimal(1), f"Circuit breaker '{c['name']}' is {c['state']} in this process")
            for c in snap.get("circuits", []) if c["state"] != "closed"]


def sandbox_reaper_stale(snap, threshold, _s):
    if "sandbox_reaper" not in snap:  # section not collected (older snapshot shape)
        return []
    r = snap["sandbox_reaper"]
    if not _ok(r) or not _ok(snap.get("workers", {})):
        return []
    if not r.get("reported"):
        # Only meaningful where a sandbox worker runs (it executes the reaper).
        if snap["workers"].get("by_queue", {}).get("sandbox", 0) > 0:
            return [Finding("unreported", Decimal(0), "Sandbox orphan reaper has not reported a pass")]
        return []
    age = r.get("last_ok_age_seconds")
    if age is None or age > threshold:
        shown = "never" if age is None else f"{int(age)}s ago"
        return [Finding("failing", Decimal(str(age or 0)),
                        f"Sandbox orphan reaper: last error-free pass {shown}, "
                        f"{r.get('consecutive_error_passes', 0)} consecutive failing passes")]
    return []


def backup_stale(snap, threshold, settings):
    b = snap.get("backup", {})
    if not b.get("configured"):
        if getattr(settings, "environment", "") == "production":
            return [Finding("unconfigured", Decimal(0),
                            "Backup monitoring is not configured (BACKUP_STATUS_FILE unset): backups are not checked")]
        return []
    if "error" in b:
        return [Finding("", Decimal(0), "Backup status file is unreadable")]
    out = []
    if b["last_success_age_seconds"] > threshold:
        out.append(Finding("age", Decimal(str(b["last_success_age_seconds"])),
                           f"Last successful backup is {int(b['last_success_age_seconds'] / 3600)}h old"))
    if not b.get("verified") or not b.get("encrypted"):
        out.append(Finding("quality", Decimal(0), "Latest backup is not both encrypted and integrity-verified"))
    return out


# ----- database rules ------------------------------------------------------------
async def budget_users(session, settings, threshold):
    from app.services.cost_service import CostService

    return [Finding(f"user:{uid}", ratio, f"User {uid} used {ratio:.0%} of the monthly cost budget (${used:.2f} / ${limit:.2f})",
                    {"used_usd": str(used), "limit_usd": str(limit)})
            for uid, used, limit, ratio in await CostService(session).user_budget_ratios(settings) if ratio >= threshold]


async def budget_orgs(session, settings, threshold):
    from app.services.cost_service import CostService

    return [Finding(f"org:{oid}", ratio, f"Organization {oid} used {ratio:.0%} of its monthly cost budget (${used:.2f} / ${limit:.2f})",
                    {"used_usd": str(used), "limit_usd": str(limit)})
            for oid, used, limit, ratio in await CostService(session).org_budget_ratios() if ratio >= threshold]


async def platform_daily_cost(session, settings, threshold):
    """threshold = USD per UTC day; 0 disables (no platform budget configured)."""
    from app.services.cost_service import CostService

    if not threshold:
        return []
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    cost = await CostService(session).total(today)
    return [Finding("", cost, f"Provider spend today is ${cost:.2f} (budget ${threshold:.2f})")] if cost > threshold else []


async def security_denials(session, settings, threshold):
    since = datetime.now(timezone.utc) - timedelta(minutes=15)
    rows = (await session.execute(
        select(AuditLog.action, func.count(AuditLog.id)).where(AuditLog.created_at >= since, AuditLog.outcome.in_(("failure", "denied")))
        .group_by(AuditLog.action).order_by(func.count(AuditLog.id).desc()).limit(10))).all()
    total = sum(n for _, n in rows)
    if total > threshold:
        return [Finding("", Decimal(total), f"{total} failed/denied security events in 15 minutes",
                        {"top_actions": {a: int(n) for a, n in rows}})]
    return []


async def audit_integrity(session, settings, _threshold):
    from app.services.audit_integrity_service import AuditIntegrityService

    result = await AuditIntegrityService(session, settings).verify()
    if result.ok:
        return []
    return [Finding("", Decimal(1), f"Audit log verification FAILED: {result.problem}", result.as_dict())]


def _r(key, title, description, unit, threshold, severity, category, snapshot_eval=None, db_eval=None):
    return RuleDef(key, title, description, unit, Decimal(str(threshold)), severity, category, snapshot_eval, db_eval)


CATALOG: dict[str, RuleDef] = {r.key: r for r in (
    _r("outbox_backlog", "Outbox backlog", "Oldest pending outbox row age", "seconds", 60, "page", "queues", outbox_backlog),
    _r("queue_backlog", "Queue backlog", "Tasks waiting in a broker queue", "tasks", 200, "warn", "queues", queue_backlog),
    _r("workers_missing", "Workers missing", "Live workers per configured queue below this count", "workers", 1, "page", "workers", workers_missing),
    _r("executions_pending", "Executions pending", "Executions waiting to start", "executions", 50, "warn", "queues", executions_pending),
    _r("execution_failure_ratio", "Execution failure ratio", "Failed share of recent executions (min 10)", "ratio", 0.25, "page", "providers", execution_failure_ratio),
    _r("jobs_failing", "Background jobs failing", "Failed background jobs in 15 min", "jobs", 5, "warn", "workers", jobs_failing),
    _r("db_connections", "Database connections", "PostgreSQL connections / max_connections", "ratio", 0.8, "page", "database", db_connections),
    _r("db_long_transaction", "Long database transaction", "Longest running statement/transaction", "seconds", 300, "warn", "database", db_long_transaction),
    _r("redis_memory", "Redis memory", "used_memory / maxmemory", "ratio", 0.85, "page", "redis", redis_memory),
    _r("dependency_down", "Dependency unreachable", "Database/Redis/broker could not be queried", "flag", 0, "page", "api", dependency_down),
    _r("disk_usage", "Disk usage", "Used share of file/sandbox volumes", "ratio", 0.85, "warn", "resources", disk_usage),
    _r("sandbox_failures", "Sandbox failures", "Failed/timed-out sandbox runs in 15 min", "runs", 5, "warn", "sandbox", sandbox_failures),
    _r("sandbox_queue_age", "Sandbox queue age", "Oldest queued sandbox run", "seconds", 300, "warn", "sandbox", sandbox_queue_age),
    _r("browser_failures", "Browser failures", "Failed/timed-out browser actions in 15 min", "actions", 5, "warn", "browser", browser_failures),
    _r("payment_failures", "Payment failures", "Failed payments in the last hour", "payments", 3, "page", "billing", payment_failures),
    _r("webhook_failures", "Billing webhook failures", "Failed/dead billing webhook events", "events", 0, "page", "billing", webhook_failures),
    _r("circuit_open", "Provider circuit open", "A dependency circuit breaker is not closed", "flag", 0, "warn", "providers", circuit_open),
    _r("sandbox_reaper_stale", "Sandbox reaper failing", "Seconds since the last error-free orphan-reaper pass", "seconds", 900, "warn", "sandbox", sandbox_reaper_stale),
    _r("backup_stale", "Backup stale/unverified", "Age of last verified backup", "seconds", 93600, "page", "backup", backup_stale),
    _r("budget_users", "User cost budget", "User monthly cost / limit", "ratio", 0.8, "warn", "cost", db_eval=budget_users),
    _r("budget_orgs", "Organization cost budget", "Org monthly cost / limit", "ratio", 0.8, "warn", "cost", db_eval=budget_orgs),
    _r("platform_daily_cost", "Platform daily spend", "Provider spend per UTC day (0 = disabled)", "usd", 0, "warn", "cost", db_eval=platform_daily_cost),
    _r("security_denials", "Security failures", "Failed/denied audited events in 15 min", "events", 50, "warn", "security", db_eval=security_denials),
    _r("audit_integrity", "Audit integrity", "Audit log seal verification", "flag", 0, "page", "security", db_eval=audit_integrity),
)}

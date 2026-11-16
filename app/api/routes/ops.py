"""Operations API for platform administrators (admin:ops:read / :write).

Dashboards read this; nothing here returns user content -- aggregates, ages,
ids of incidents. An API key never carries platform permissions.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import require_permission
from app.cache.redis_client import get_redis
from app.core.config import Settings, get_settings
from app.core.permissions import Permission
from app.database.session import get_db_session
from app.domain.audit.models import AuditLog
from app.domain.ops.models import OpsAlertEvent
from app.domain.users.models import User
from app.services import ops_collector
from app.services.alerting_service import AlertingService
from app.services.audit_integrity_service import AuditIntegrityService
from app.services.audit_service import AuditService
from app.services.cost_service import CostService

router = APIRouter(prefix="/api/v1/admin/ops", tags=["operations"])
_read = Depends(require_permission(Permission.admin_ops_read))
_write = Depends(require_permission(Permission.admin_ops_write))


class AlertRuleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    threshold: Decimal | None = Field(default=None, ge=0, le=Decimal("1e12"))
    severity: Literal["info", "warn", "page"] | None = None
    cooldown_seconds: int | None = Field(default=None, ge=60, le=7 * 86400)
    reset: bool = False


def _event(e: OpsAlertEvent) -> dict:
    return {
        "id": e.id, "rule": e.rule_key, "fingerprint": e.fingerprint, "severity": e.severity, "status": e.status,
        "value": None if e.value is None else str(e.value), "threshold": None if e.threshold is None else str(e.threshold),
        "summary": e.summary, "details": e.details, "first_fired_at": e.first_fired_at, "last_seen_at": e.last_seen_at,
        "resolved_at": e.resolved_at, "notify_count": e.notify_count, "acknowledged_at": e.acknowledged_at,
        "acknowledged_by": e.acknowledged_by,
    }


async def _snapshot(session: AsyncSession, settings: Settings) -> dict:
    broker = Redis.from_url(settings.celery_broker_url, socket_timeout=3, socket_connect_timeout=3)
    try:
        return await ops_collector.snapshot(session, get_redis(settings), broker, settings)
    finally:
        await broker.aclose()


@router.get("/summary")
async def summary(_a: User = _read, session: AsyncSession = Depends(get_db_session),
                  settings: Settings = Depends(get_settings)) -> dict:
    """The single document the operations dashboard renders: API, database,
    Redis, workers, queues, sandbox, browser, billing, providers (circuits),
    resources, backup, plus open alert counts."""
    snap = await _snapshot(session, settings)
    firing = {sev: n for sev, n in (await session.execute(
        select(OpsAlertEvent.severity, func.count(OpsAlertEvent.id)).where(OpsAlertEvent.status == "firing")
        .group_by(OpsAlertEvent.severity))).all()}
    snap["alerts_firing"] = {"info": 0, "warn": 0, "page": 0, **firing}
    snap["audit_integrity"] = await AuditIntegrityService(session, settings).stats()
    snap["capacity"] = capacity(settings, snap)
    return snap


def capacity(settings: Settings, snap: dict) -> dict:
    """Connection budget arithmetic for horizontal scaling decisions."""
    per_api = settings.db_pool_size + settings.db_max_overflow
    per_worker_process = settings.celery_worker_concurrency  # NullPool: <= 1 connection per running task
    max_conn = snap.get("database", {}).get("max_connections")
    out = {"per_api_replica_max_connections": per_api,
           "per_worker_replica_max_connections": per_worker_process, "postgres_max_connections": max_conn}
    if max_conn:
        reserve = 10  # superuser/maintenance/monitoring headroom
        out["note"] = (f"api_replicas*{per_api} + worker_replicas*{per_worker_process} must stay <= {max_conn - reserve} "
                       f"(max_connections minus {reserve} reserved)")
    return out


@router.get("/database/advice")
async def database_advice(_a: User = _read, session: AsyncSession = Depends(get_db_session)) -> dict:
    """Index and query-performance findings (missing FK indexes, unused
    indexes, bloat, seq-scan-heavy tables, top statements if pg_stat_statements
    is enabled). Read-only; statement text is normalised and parameter-free."""
    return await ops_collector.database_advice(session)


@router.get("/alerts")
async def list_alerts(status: Literal["firing", "resolved"] | None = None, before_id: int | None = Query(default=None, ge=1),
                      limit: int = Query(default=50, ge=1, le=200), _a: User = _read,
                      session: AsyncSession = Depends(get_db_session)) -> list[dict]:
    return [_event(e) for e in await AlertingService(session).list_events(status=status, before_id=before_id, limit=limit)]


@router.post("/alerts/{event_id}/acknowledge")
async def acknowledge(event_id: int, request: Request, admin: User = _write,
                      session: AsyncSession = Depends(get_db_session)) -> dict:
    event = await AlertingService(session).acknowledge(event_id, admin.id)
    await AuditService(session).record("ops.alert_acknowledged", actor_user_id=admin.id, resource_type="ops_alert",
                                       resource_id=event_id, details={"rule": event.rule_key}, request=request)
    await session.commit()
    return _event(event)


@router.post("/alerts/evaluate")
async def evaluate_now(request: Request, admin: User = _write, session: AsyncSession = Depends(get_db_session),
                       settings: Settings = Depends(get_settings)) -> dict:
    """Runs one evaluation pass immediately (the schedule keeps running)."""
    broker = Redis.from_url(settings.celery_broker_url, socket_timeout=3, socket_connect_timeout=3)
    try:
        result = await AlertingService(session, settings).evaluate(get_redis(settings), broker)
    finally:
        await broker.aclose()
    await session.commit()
    return result


@router.get("/alert-rules")
async def alert_rules(_a: User = _read, session: AsyncSession = Depends(get_db_session),
                      settings: Settings = Depends(get_settings)) -> list[dict]:
    return [r.as_dict() for r in await AlertingService(session, settings).effective_rules()]


@router.put("/alert-rules/{rule_key}")
async def update_alert_rule(rule_key: str, body: AlertRuleUpdate, request: Request, admin: User = _write,
                            session: AsyncSession = Depends(get_db_session),
                            settings: Settings = Depends(get_settings)) -> dict:
    rule = await AlertingService(session, settings).update_rule(
        rule_key, admin.id, enabled=body.enabled, threshold=body.threshold, severity=body.severity,
        cooldown_seconds=body.cooldown_seconds, reset=body.reset)
    await AuditService(session).record(
        "ops.alert_rule_updated", actor_user_id=admin.id, resource_type="ops_alert_rule", resource_id=rule_key,
        details=body.model_dump(mode="json", exclude_unset=True), request=request)
    await session.commit()
    return rule.as_dict()


@router.get("/costs")
async def costs(days: int = Query(default=30, ge=1, le=366), _a: User = _read,
                session: AsyncSession = Depends(get_db_session)) -> dict:
    """Provider cost: today / month-to-date, by day, by model, top users and
    organizations (attribution described in app/services/cost_service.py)."""
    return await CostService(session).overview(days)


@router.get("/audit-integrity")
async def audit_integrity(_a: User = _read, session: AsyncSession = Depends(get_db_session),
                          settings: Settings = Depends(get_settings)) -> dict:
    service = AuditIntegrityService(session, settings)
    return {**(await service.verify()).as_dict(), **(await service.stats())}


@router.post("/audit-integrity/seal")
async def seal_now(admin: User = _write, session: AsyncSession = Depends(get_db_session),
                   settings: Settings = Depends(get_settings)) -> dict:
    sealed = await AuditIntegrityService(session, settings).seal_pending()
    await session.commit()
    return {"rows_sealed": sealed}


@router.get("/security-events")
async def security_events(hours: int = Query(default=24, ge=1, le=24 * 30), _a: User = _read,
                          session: AsyncSession = Depends(get_db_session)) -> dict:
    """Failed/denied audited events grouped by action, plus an hourly series."""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    by_action = (await session.execute(
        select(AuditLog.action, AuditLog.outcome, func.count(AuditLog.id))
        .where(AuditLog.created_at >= since, AuditLog.outcome.in_(("failure", "denied")))
        .group_by(AuditLog.action, AuditLog.outcome).order_by(func.count(AuditLog.id).desc()).limit(50))).all()
    hour = func.date_trunc("hour", AuditLog.created_at)
    series = (await session.execute(
        select(hour, func.count(AuditLog.id)).where(AuditLog.created_at >= since, AuditLog.outcome.in_(("failure", "denied")))
        .group_by(hour).order_by(hour))).all()
    return {"window_hours": hours,
            "by_action": [{"action": a, "outcome": o, "count": int(n)} for a, o, n in by_action],
            "hourly": [{"hour": h, "count": int(n)} for h, n in series]}

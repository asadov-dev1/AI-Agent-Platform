"""Alert evaluation: turns rule findings into durable incidents and notifies.

Per evaluation (Celery Beat, every ALERT_EVALUATION_INTERVAL_SECONDS):
  1. one operational snapshot (app/services/ops_collector.py);
  2. every enabled rule is evaluated with its EFFECTIVE config (code default
     overridden by ``ops_alert_rules``);
  3. each finding opens or refreshes the single firing incident for its
     fingerprint (``rule:subject``) -- repeated evaluations never duplicate;
  4. an incident whose condition no longer holds is resolved;
  5. notifications go out on open, on re-notify after the cooldown (unless
     acknowledged) and on resolve: structured log always, signed webhook when
     ALERT_WEBHOOK_URL is set.

A rule that raises is skipped and its open incidents are left untouched (a
broken evaluator must not mass-resolve real incidents). Notification delivery
failures are logged and never abort the evaluation. Payloads are redacted.
"""
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.circuit_breaker import CircuitOpenError, get_breaker
from app.core.config import Settings, get_settings
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.logging import get_logger
from app.core.redaction import redact_value
from app.domain.ops.models import ALERT_SEVERITIES, OpsAlertEvent, OpsAlertRule
from app.services import ops_collector
from app.services.alert_rules import CATALOG, Finding, RuleDef

logger = get_logger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


class EffectiveRule:
    def __init__(self, rule: RuleDef, override: OpsAlertRule | None, settings: Settings):
        self.rule = rule
        self.enabled = True if override is None else override.enabled
        self.threshold = rule.threshold if override is None or override.threshold is None else Decimal(override.threshold)
        self.severity = rule.severity if override is None or override.severity is None else override.severity
        self.cooldown = settings.alert_default_cooldown_seconds if override is None or override.cooldown_seconds is None \
            else override.cooldown_seconds
        self.overridden = override is not None

    def as_dict(self) -> dict:
        return {"key": self.rule.key, "title": self.rule.title, "description": self.rule.description,
                "category": self.rule.category, "unit": self.rule.unit, "enabled": self.enabled,
                "threshold": str(self.threshold), "default_threshold": str(self.rule.threshold),
                "severity": self.severity, "default_severity": self.rule.severity,
                "cooldown_seconds": self.cooldown, "overridden": self.overridden}


class AlertingService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()

    # ----- configuration --------------------------------------------------
    async def effective_rules(self) -> list[EffectiveRule]:
        overrides = {o.rule_key: o for o in (await self._session.execute(select(OpsAlertRule))).scalars()}
        return [EffectiveRule(r, overrides.get(r.key), self._settings) for r in CATALOG.values()]

    async def update_rule(self, key: str, actor_id: int, *, enabled: bool | None = None,
                          threshold: Decimal | None = None, severity: str | None = None,
                          cooldown_seconds: int | None = None, reset: bool = False) -> EffectiveRule:
        if key not in CATALOG:
            raise NotFoundError("Unknown alert rule")
        if severity is not None and severity not in ALERT_SEVERITIES:
            raise ValidationAppError("severity must be one of: " + ", ".join(ALERT_SEVERITIES))
        if threshold is not None and threshold < 0:
            raise ValidationAppError("threshold must not be negative")
        row = (await self._session.execute(select(OpsAlertRule).where(OpsAlertRule.rule_key == key))).scalar_one_or_none()
        if reset:
            if row is not None:
                await self._session.delete(row)
                await self._session.flush()
            row = None
        else:
            if row is None:
                row = OpsAlertRule(rule_key=key, enabled=True)
                self._session.add(row)
            if enabled is not None:
                row.enabled = enabled
            if threshold is not None:
                row.threshold = threshold
            if severity is not None:
                row.severity = severity
            if cooldown_seconds is not None:
                row.cooldown_seconds = cooldown_seconds
            row.updated_by = actor_id
            await self._session.flush()
        return EffectiveRule(CATALOG[key], row, self._settings)

    # ----- evaluation -----------------------------------------------------
    async def evaluate(self, redis=None, broker=None) -> dict:
        settings = self._settings
        snapshot = await ops_collector.snapshot(self._session, redis, broker, settings)
        opened = refreshed = resolved = errors = 0
        for effective in await self.effective_rules():
            rule = effective.rule
            if not effective.enabled:
                resolved += await self._resolve_missing(rule.key, set(), effective)
                continue
            try:
                if rule.snapshot_eval is not None:
                    findings = rule.snapshot_eval(snapshot, effective.threshold, settings)
                else:
                    async with self._session.begin_nested():
                        findings = await rule.db_eval(self._session, settings, effective.threshold)
            except Exception as exc:
                errors += 1
                logger.error("alert_rule_failed", extra={"rule": rule.key, "error_type": type(exc).__name__})
                continue
            seen = set()
            for finding in findings:
                fingerprint = f"{rule.key}:{finding.subject}"[:160]
                seen.add(fingerprint)
                if await self._open_or_refresh(effective, fingerprint, finding):
                    opened += 1
                else:
                    refreshed += 1
            resolved += await self._resolve_missing(rule.key, seen, effective)
        await self._session.flush()
        return {"opened": opened, "refreshed": refreshed, "resolved": resolved, "rule_errors": errors}

    async def _open_or_refresh(self, effective: EffectiveRule, fingerprint: str, finding: Finding) -> bool:
        now = _now()
        event = (await self._session.execute(
            select(OpsAlertEvent).where(OpsAlertEvent.fingerprint == fingerprint, OpsAlertEvent.status == "firing")
            .with_for_update())).scalar_one_or_none()
        details = redact_value(finding.details)
        if event is None:
            event = OpsAlertEvent(rule_key=effective.rule.key, fingerprint=fingerprint, severity=effective.severity,
                                  status="firing", value=finding.value, threshold=effective.threshold,
                                  summary=finding.summary[:300], details=details, first_fired_at=now, last_seen_at=now)
            self._session.add(event)
            await self._session.flush()
            await self._notify("firing", event)
            event.last_notified_at, event.notify_count = now, 1
            return True
        event.value, event.summary, event.details, event.last_seen_at = finding.value, finding.summary[:300], details, now
        event.severity, event.threshold = effective.severity, effective.threshold
        due = event.last_notified_at is None or now - event.last_notified_at >= timedelta(seconds=effective.cooldown)
        if due and event.acknowledged_at is None:
            await self._notify("firing", event, reminder=True)
            event.last_notified_at, event.notify_count = now, event.notify_count + 1
        return False

    async def _resolve_missing(self, rule_key: str, seen: set[str], effective: EffectiveRule) -> int:
        open_events = (await self._session.execute(
            select(OpsAlertEvent).where(OpsAlertEvent.rule_key == rule_key, OpsAlertEvent.status == "firing")
            .with_for_update())).scalars().all()
        count = 0
        for event in open_events:
            if event.fingerprint in seen:
                continue
            event.status, event.resolved_at = "resolved", _now()
            await self._notify("resolved", event)
            count += 1
        return count

    # ----- notification ---------------------------------------------------------
    def _payload(self, state: str, event: OpsAlertEvent, reminder: bool) -> dict:
        return redact_value({
            "state": state, "reminder": reminder, "rule": event.rule_key, "severity": event.severity,
            "summary": event.summary, "value": None if event.value is None else str(event.value),
            "threshold": None if event.threshold is None else str(event.threshold), "details": event.details,
            "incident_id": event.id, "fired_at": event.first_fired_at.isoformat() if event.first_fired_at else None,
            "environment": self._settings.environment, "release": self._settings.effective_release_version,
        })

    async def _notify(self, state: str, event: OpsAlertEvent, reminder: bool = False) -> None:
        payload = self._payload(state, event, reminder)
        level = logger.warning if state == "firing" else logger.info
        level("ops_alert", extra={"alert_state": state, "alert_rule": event.rule_key, "alert_severity": event.severity,
                                  "alert_summary": event.summary, "reminder": reminder})
        url = self._settings.alert_webhook_url
        if url:
            await deliver_webhook(url, self._settings.alert_webhook_secret, payload, self._settings)

    # ----- operator actions -------------------------------------------------------
    async def acknowledge(self, event_id: int, actor_id: int) -> OpsAlertEvent:
        event = (await self._session.execute(select(OpsAlertEvent).where(OpsAlertEvent.id == event_id))).scalar_one_or_none()
        if event is None:
            raise NotFoundError("Alert not found")
        if event.acknowledged_at is None:
            event.acknowledged_by, event.acknowledged_at = actor_id, _now()
            await self._session.flush()
        return event

    async def list_events(self, *, status: str | None, before_id: int | None, limit: int) -> list[OpsAlertEvent]:
        stmt = select(OpsAlertEvent).order_by(OpsAlertEvent.id.desc()).limit(limit)
        if status:
            stmt = stmt.where(OpsAlertEvent.status == status)
        if before_id:
            stmt = stmt.where(OpsAlertEvent.id < before_id)
        return list((await self._session.execute(stmt)).scalars())


def sign(secret: str, body: bytes, timestamp: str) -> str:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


async def deliver_webhook(url: str, secret: str, payload: dict, settings: Settings) -> bool:
    """Signed (HMAC-SHA256 over ``timestamp.body``) alert delivery with its own
    circuit breaker: a dead alert sink must not slow every evaluation."""
    breaker = get_breaker("alert_webhook", settings.circuit_failure_threshold, settings.circuit_reset_timeout_seconds)
    try:
        breaker.before_call()
    except CircuitOpenError:
        return False
    body = json.dumps(payload, default=str, sort_keys=True).encode()
    timestamp = str(int(_now().timestamp()))
    headers = {"Content-Type": "application/json", "X-Alert-Timestamp": timestamp}
    if secret:
        headers["X-Alert-Signature"] = "sha256=" + sign(secret, body, timestamp)
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as client:
            response = await client.post(url, content=body, headers=headers)
        if response.status_code >= 500:
            raise httpx.HTTPError(f"status {response.status_code}")
        breaker.record_success()
        return response.status_code < 400
    except httpx.HTTPError as exc:
        breaker.record_failure()
        logger.warning("alert_webhook_failed", extra={"error_type": type(exc).__name__})
        return False

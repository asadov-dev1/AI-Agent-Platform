"""Phase 15: operations API, alerting lifecycle, audit integrity, cost
attribution, secret rotation, scrape metrics."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text, update

from app.core.config import get_settings
from app.core.exceptions import ValidationAppError
from app.domain.audit.models import AuditLog
from app.domain.ops.models import AuditSeal, OpsAlertEvent
from app.domain.usages.models import UsageRecord
from app.services import alerting_service, ops_collector
from app.services.alerting_service import AlertingService
from app.services.audit_integrity_service import AuditIntegrityService
from app.services.audit_service import AuditService
from app.services.cost_service import CostService, month_start
from tests.org_helpers import relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import make_admin, register_and_login, user_id_of

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")
OPS = "/api/v1/admin/ops"


def _snap(**over):
    snap = {
        "outbox": {"oldest_pending_age_seconds": 0.0}, "queues": {"depths": {"chat": 0}, "total": 0},
        "workers": {"count": 1, "by_queue": {"chat": 1, "sandbox": 1}}, "executions": {"open": {}, "recent_total": 0, "recent_failure_ratio": 0},
        "jobs": {"failed_recent": 0}, "database": {"connection_ratio": 0.1, "connections": 10, "max_connections": 100, "longest_tx_seconds": 0},
        "redis": {"memory_ratio": 0.1}, "resources": {}, "sandbox": {"failed_recent": 0, "oldest_queued_age_seconds": 0},
        "browser": {"failed_recent": 0}, "billing": {"webhook_failed": 0, "webhook_dead": 0, "payments_failed_recent": 0},
        "backup": {"configured": False}, "circuits": [],
    }
    snap.update(over)
    return snap


@pytest.fixture
def fake_snapshot(monkeypatch):
    holder = {"snap": _snap()}

    async def snapshot(session, redis, broker, settings):
        return holder["snap"]

    monkeypatch.setattr(ops_collector, "snapshot", snapshot)
    return holder


@pytest.fixture
def sent(monkeypatch):
    calls = []

    async def deliver(url, secret, payload, settings):
        calls.append(payload)
        return True

    monkeypatch.setattr(alerting_service, "deliver_webhook", deliver)
    monkeypatch.setattr(get_settings(), "alert_webhook_url", "https://alerts.example.test/hook")
    return calls


# ----- access control -----------------------------------------------------------
async def test_ops_api_requires_admin_permission(client, db_session):
    user = await register_and_login(client, "ops_user")
    assert (await client.get(f"{OPS}/summary")).status_code == 401
    for path in ("summary", "alerts", "alert-rules", "costs", "audit-integrity", "security-events"):
        assert (await client.get(f"{OPS}/{path}", headers=user)).status_code == 403, path
    assert (await client.put(f"{OPS}/alert-rules/outbox_backlog", json={"enabled": False}, headers=user)).status_code == 403
    admin = await register_and_login(client, "ops_admin")
    await make_admin(db_session, await user_id_of(client, admin))
    summary = await client.get(f"{OPS}/summary", headers=admin)
    assert summary.status_code == 200, summary.text
    body = summary.json()
    for section in ("database", "redis", "queues", "workers", "sandbox", "browser", "billing", "circuits", "capacity", "alerts_firing"):
        assert section in body
    assert body["database"]["max_connections"] > 0 and "error" not in body["redis"]
    # API keys never carry platform permissions.
    key = (await client.post("/api/v1/developer/keys", json={"name": "k", "scopes": ["usage:read"]}, headers=admin)).json()["key"]
    assert (await client.get(f"{OPS}/summary", headers={"Authorization": f"Bearer {key}"})).status_code in (401, 403)


# ----- alert lifecycle --------------------------------------------------------------
async def test_alert_opens_once_refreshes_and_resolves(db_session, fake_snapshot, sent):
    service = AlertingService(db_session)
    fake_snapshot["snap"] = _snap(outbox={"oldest_pending_age_seconds": 500.0})
    first = await service.evaluate()
    assert first["opened"] == 1
    again = await service.evaluate()
    assert again["opened"] == 0 and again["refreshed"] == 1  # same incident, no duplicate
    events = (await db_session.execute(select(OpsAlertEvent).where(OpsAlertEvent.rule_key == "outbox_backlog"))).scalars().all()
    assert len(events) == 1 and events[0].status == "firing" and events[0].severity == "page"
    assert [c["state"] for c in sent] == ["firing"]  # reminder only after cooldown

    fake_snapshot["snap"] = _snap()
    done = await service.evaluate()
    assert done["resolved"] == 1
    assert sent[-1]["state"] == "resolved"
    await db_session.refresh(events[0])
    assert events[0].status == "resolved" and events[0].resolved_at is not None


async def test_cooldown_reminder_and_acknowledge_suppress_noise(db_session, fake_snapshot, sent):
    service = AlertingService(db_session)
    fake_snapshot["snap"] = _snap(jobs={"failed_recent": 9})
    await service.evaluate()
    event = (await db_session.execute(select(OpsAlertEvent))).scalars().one()
    event.last_notified_at = datetime.now(timezone.utc) - timedelta(hours=2)
    await db_session.flush()
    await service.evaluate()
    assert [c["reminder"] for c in sent] == [False, True]
    event.last_notified_at = datetime.now(timezone.utc) - timedelta(hours=2)
    event.acknowledged_at = datetime.now(timezone.utc)
    await db_session.flush()
    await service.evaluate()
    assert len(sent) == 2  # acknowledged incidents stay quiet


async def test_threshold_override_disable_and_validation(db_session, client, fake_snapshot, sent):
    admin = await register_and_login(client, "ops_cfg")
    uid = await user_id_of(client, admin)
    service = AlertingService(db_session)
    fake_snapshot["snap"] = _snap(queues={"depths": {"chat": 150}, "total": 150})
    assert (await service.evaluate())["opened"] == 0  # default threshold 200
    await service.update_rule("queue_backlog", uid, threshold=Decimal(100), severity="page")
    result = await service.evaluate()
    assert result["opened"] == 1
    event = (await db_session.execute(select(OpsAlertEvent).where(OpsAlertEvent.rule_key == "queue_backlog"))).scalars().one()
    assert event.fingerprint == "queue_backlog:queue:chat" and event.severity == "page"
    await service.update_rule("queue_backlog", uid, enabled=False)
    assert (await service.evaluate())["resolved"] == 1  # disabling resolves
    await service.update_rule("queue_backlog", uid, reset=True)
    assert [r for r in await service.effective_rules() if r.rule.key == "queue_backlog"][0].overridden is False
    with pytest.raises(ValidationAppError):
        await service.update_rule("queue_backlog", uid, severity="loud")


async def test_failing_rule_never_mass_resolves(db_session, fake_snapshot, sent, monkeypatch):
    service = AlertingService(db_session)
    fake_snapshot["snap"] = _snap(outbox={"oldest_pending_age_seconds": 900.0})
    await service.evaluate()
    from app.services import alert_rules

    def boom(*a):
        raise RuntimeError("evaluator bug")

    original = alert_rules.CATALOG["outbox_backlog"]
    patched = alert_rules.RuleDef(**{**original.__dict__, "snapshot_eval": boom})
    monkeypatch.setitem(alert_rules.CATALOG, "outbox_backlog", patched)
    result = await service.evaluate()
    assert result["rule_errors"] == 1 and result["resolved"] == 0
    still = (await db_session.execute(select(OpsAlertEvent).where(OpsAlertEvent.status == "firing"))).scalars().all()
    assert len(still) == 1


async def test_payment_webhook_queue_resource_rules(db_session, fake_snapshot, sent):
    fake_snapshot["snap"] = _snap(
        billing={"webhook_failed": 2, "webhook_dead": 1, "payments_failed_recent": 5},
        workers={"count": 0, "by_queue": {}}, resources={"file_storage": {"used_ratio": 0.93}},
        redis={"memory_ratio": 0.95}, database={"connection_ratio": 0.9, "connections": 90, "max_connections": 100, "longest_tx_seconds": 1},
        circuits=[{"name": "openrouter", "state": "open", "consecutive_failures": 5}],
    )
    await AlertingService(db_session).evaluate()
    rules = {e.rule_key for e in (await db_session.execute(select(OpsAlertEvent))).scalars()}
    assert {"payment_failures", "webhook_failures", "workers_missing", "disk_usage", "redis_memory",
            "db_connections", "circuit_open"} <= rules


async def test_dependency_failure_is_reported_not_swallowed(db_session, fake_snapshot, sent):
    fake_snapshot["snap"] = _snap(redis={"error": "ConnectionError"})
    await AlertingService(db_session).evaluate()
    events = (await db_session.execute(select(OpsAlertEvent).where(OpsAlertEvent.rule_key == "dependency_down"))).scalars().all()
    assert [e.fingerprint for e in events] == ["dependency_down:dep:redis"]


def test_webhook_signature_is_verifiable():
    body, ts = b'{"a":1}', "1700000000"
    sig = alerting_service.sign("s" * 24, body, ts)
    import hashlib, hmac
    assert sig == hmac.new(b"s" * 24, ts.encode() + b"." + body, hashlib.sha256).hexdigest()


# ----- real collector against the live test stack -----------------------------------
async def test_collector_reports_real_dependencies(db_session):
    from app.cache.redis_client import get_redis
    from redis.asyncio import Redis

    settings = get_settings()
    broker = Redis.from_url(settings.celery_broker_url)
    try:
        snap = await ops_collector.snapshot(db_session, get_redis(settings), broker, settings)
    finally:
        await broker.aclose()
    assert snap["database"]["connections"] >= 1 and snap["redis"]["ping_ms"] >= 0
    assert "chat" in snap["queues"]["depths"] and snap["outbox"]["oldest_pending_age_seconds"] == 0
    # a section failure is isolated: the rest of the snapshot is still produced
    broken = await ops_collector.snapshot(db_session, None, None, settings)
    assert "error" in broken["redis"] and "error" not in broken["database"]


# ----- audit integrity -----------------------------------------------------------------
async def _audit_rows(db_session, n=5):
    service = AuditService(db_session)
    for i in range(n):
        await service.record(f"test.action_{i}", outcome="success", details={"i": i})
    await db_session.flush()


FUTURE = datetime.now(timezone.utc) + timedelta(hours=1)


async def test_audit_seal_detects_modification_deletion_and_forgery(db_session):
    service = AuditIntegrityService(db_session)
    await _audit_rows(db_session)
    assert await service.seal_pending(now=FUTURE) == 5
    assert await service.seal_pending(now=FUTURE) == 0
    await _audit_rows(db_session, 3)
    assert await service.seal_pending(now=FUTURE) == 3
    assert (await service.verify()).ok

    ids = (await db_session.execute(select(AuditLog.id).order_by(AuditLog.id))).scalars().all()
    await db_session.execute(update(AuditLog).where(AuditLog.id == ids[1]).values(outcome="denied"))
    bad = await service.verify()
    assert not bad.ok and "modified" in bad.problem

    await db_session.execute(update(AuditLog).where(AuditLog.id == ids[1]).values(outcome="success"))
    assert (await service.verify()).ok
    await db_session.execute(text("DELETE FROM audit_logs WHERE id = :i"), {"i": ids[2]})
    gone = await service.verify()
    assert not gone.ok and "deleted" in gone.problem


async def test_audit_seal_mac_forgery_and_key_rotation(db_session, monkeypatch):
    service = AuditIntegrityService(db_session)
    await _audit_rows(db_session)
    await service.seal_pending(now=FUTURE)
    seal = (await db_session.execute(select(AuditSeal))).scalars().one()
    settings = get_settings()
    # Rotating APP_SECRET_KEY with the old key in the window keeps seals valid...
    monkeypatch.setattr(settings, "app_secret_key_previous", settings.app_secret_key)
    monkeypatch.setattr(settings, "app_secret_key", "rotated-" + "x" * 40)
    assert (await AuditIntegrityService(db_session, settings).verify()).ok
    # ...but once the old key is gone the seal can no longer be authenticated.
    monkeypatch.setattr(settings, "app_secret_key_previous", "")
    assert not (await AuditIntegrityService(db_session, settings).verify()).ok
    # A forged seal over altered rows cannot be authenticated without the key.
    monkeypatch.undo()
    seal.mac = "0" * 64
    await db_session.flush()
    assert (await service.verify()).problem == "seal authentication failed"


async def test_seal_lag_protects_in_flight_rows(db_session):
    await _audit_rows(db_session)
    assert await AuditIntegrityService(db_session).seal_pending() == 0  # too fresh to seal


# ----- secret rotation --------------------------------------------------------------------
def test_secret_ring_decrypts_old_ciphertext_and_rotates(monkeypatch):
    from app.marketplace import secret_box

    settings = get_settings()
    old = settings.app_secret_key
    sealed = secret_box.seal(settings, {"k": "v"}, "unit-purpose")
    monkeypatch.setattr(settings, "app_secret_key", "n" * 48)
    with pytest.raises(secret_box.SecretBoxError):
        secret_box.unseal(settings, sealed, "unit-purpose")
    monkeypatch.setattr(settings, "app_secret_key_previous", old)
    assert secret_box.unseal(settings, sealed, "unit-purpose") == {"k": "v"}
    rotated = secret_box.rotate(settings, sealed, "unit-purpose")
    monkeypatch.setattr(settings, "app_secret_key_previous", "")
    assert secret_box.unseal(settings, rotated, "unit-purpose") == {"k": "v"}  # under the NEW key alone


def test_jwt_signed_with_previous_key_verifies_only_during_window(monkeypatch):
    from app.core.exceptions import AuthenticationError
    from app.core.security import create_access_token, decode_access_token

    settings = get_settings()
    token = create_access_token(7, settings)
    monkeypatch.setattr(settings, "app_secret_key_previous", settings.app_secret_key)
    monkeypatch.setattr(settings, "app_secret_key", "z" * 48)
    assert decode_access_token(token, settings).user_id == 7
    monkeypatch.setattr(settings, "app_secret_key_previous", "")
    with pytest.raises(AuthenticationError):
        decode_access_token(token, settings)


async def test_rotate_secrets_command_reencrypts_rows(independent_session_client, independent_session, monkeypatch):
    from app.maintenance import rotate_secrets
    from app.marketplace import secret_box
    from app.domain.organizations.models import UserMfa

    client, db_session = independent_session_client, independent_session
    settings = get_settings()
    headers = await register_and_login(client, "rot_user")
    uid = await user_id_of(client, headers)
    from app.services.mfa_service import PURPOSE

    old = settings.app_secret_key
    db_session.add(UserMfa(user_id=uid, secret_encrypted=secret_box.seal(settings, {"s": "JBSWY3DP"}, PURPOSE)))
    await db_session.commit()
    monkeypatch.setattr(settings, "app_secret_key", "r" * 48)
    monkeypatch.setattr(settings, "app_secret_key_previous", old)
    dry = await rotate_secrets.rotate_all(apply=False)
    assert dry["user_mfa"]["rotated"] == 1
    assert (await rotate_secrets.rotate_all(apply=True))["user_mfa"]["rotated"] == 1
    monkeypatch.setattr(settings, "app_secret_key_previous", "")
    row = (await db_session.execute(select(UserMfa).where(UserMfa.user_id == uid))).scalar_one()
    await db_session.refresh(row)
    assert secret_box.unseal(settings, row.secret_encrypted, PURPOSE)["s"] == "JBSWY3DP"
    # a row no key can decrypt is reported, never overwritten
    row.secret_encrypted = "gAAAA-not-a-real-token"
    await db_session.commit()
    report = await rotate_secrets.rotate_all(apply=True)
    assert report["user_mfa"]["undecryptable"] == 1


# ----- cost ---------------------------------------------------------------------------------
async def test_cost_overview_attribution_and_budget(client, db_session):
    admin = await register_and_login(client, "cost_admin")
    await make_admin(db_session, await user_id_of(client, admin))
    spender = await register_and_login(client, "cost_spender")
    uid = await user_id_of(client, spender)
    now = datetime.now(timezone.utc)
    for model, cost in (("m/expensive", "4.000000"), ("m/cheap", "1.000000")):
        db_session.add(UsageRecord(user_id=uid, model_id=model, input_tokens=10, output_tokens=10, total_tokens=20, cost_usd=cost))
    await db_session.commit()
    await client.put(f"/api/v1/admin/users/{uid}/quota", json={"monthly_cost_limit_usd": "10"}, headers=admin)
    overview = (await client.get(f"{OPS}/costs", headers=admin)).json()
    assert overview["month_to_date_usd"] == "5.000000"
    assert [m["model"] for m in overview["by_model"]] == ["m/expensive", "m/cheap"]
    assert overview["top_users"][0] == {"user_id": uid, "cost_usd": "5.000000", "tokens": 40}
    ratios = await CostService(db_session).user_budget_ratios(get_settings())
    assert [(u, float(r)) for u, _, _, r in ratios] == [(uid, 0.5)]


async def test_user_budget_alert_fires_at_threshold(client, db_session, fake_snapshot, sent):
    admin = await register_and_login(client, "bud_admin")
    await make_admin(db_session, await user_id_of(client, admin))
    spender = await register_and_login(client, "bud_spender")
    uid = await user_id_of(client, spender)
    db_session.add(UsageRecord(user_id=uid, model_id="m/x", input_tokens=1, output_tokens=1, total_tokens=2, cost_usd="8.500000"))
    await db_session.commit()
    await client.put(f"/api/v1/admin/users/{uid}/quota", json={"monthly_cost_limit_usd": "10"}, headers=admin)
    await AlertingService(db_session).evaluate()
    event = (await db_session.execute(select(OpsAlertEvent).where(OpsAlertEvent.rule_key == "budget_users"))).scalars().one()
    assert event.fingerprint == f"budget_users:user:{uid}" and "85%" in event.summary


# ----- admin rule API + audit trail -------------------------------------------------------------
async def test_rule_update_is_audited_and_validated(client, db_session):
    admin = await register_and_login(client, "ops_rules")
    await make_admin(db_session, await user_id_of(client, admin))
    ok = await client.put(f"{OPS}/alert-rules/queue_backlog", json={"threshold": "50", "severity": "page"}, headers=admin)
    assert ok.status_code == 200 and Decimal(ok.json()["threshold"]) == 50 and ok.json()["overridden"]
    assert (await client.put(f"{OPS}/alert-rules/nope", json={"enabled": False}, headers=admin)).status_code == 404
    assert (await client.put(f"{OPS}/alert-rules/queue_backlog", json={"severity": "loud"}, headers=admin)).status_code == 422
    assert (await client.put(f"{OPS}/alert-rules/queue_backlog", json={"threshold": "-1"}, headers=admin)).status_code == 422
    assert (await client.put(f"{OPS}/alert-rules/queue_backlog", json={"bogus": 1}, headers=admin)).status_code == 422
    audited = (await db_session.execute(select(AuditLog).where(AuditLog.action == "ops.alert_rule_updated"))).scalars().all()
    assert len(audited) == 1


async def test_evaluate_now_and_acknowledge_via_api(client, db_session, fake_snapshot, sent):
    admin = await register_and_login(client, "ops_eval")
    await make_admin(db_session, await user_id_of(client, admin))
    fake_snapshot["snap"] = _snap(jobs={"failed_recent": 20})
    assert (await client.post(f"{OPS}/alerts/evaluate", headers=admin)).json()["opened"] == 1
    listed = (await client.get(f"{OPS}/alerts?status=firing", headers=admin)).json()
    assert len(listed) == 1 and listed[0]["rule"] == "jobs_failing"
    acked = await client.post(f"{OPS}/alerts/{listed[0]['id']}/acknowledge", headers=admin)
    assert acked.status_code == 200 and acked.json()["acknowledged_at"]
    assert (await client.post(f"{OPS}/alerts/99999/acknowledge", headers=admin)).status_code == 404
    seal = await client.get(f"{OPS}/audit-integrity", headers=admin)
    assert seal.status_code == 200 and seal.json()["ok"] is True


# ----- scrape metrics ---------------------------------------------------------------------------------
async def test_metrics_expose_service_level_series_without_secrets(client, monkeypatch):
    token = "scrape-token-0123456789abcdef"
    monkeypatch.setattr(get_settings(), "metrics_token", token)
    await register_and_login(client, "prom2")
    body = (await client.get("/metrics", headers={"Authorization": f"Bearer {token}"})).text
    for series in ("aiagent_db_connections ", "aiagent_queue_depth{queue=\"chat\"}", "aiagent_redis_memory_ratio",
                   "aiagent_workers_alive{queue=\"sandbox\"}", "aiagent_provider_cost_usd_month", "aiagent_audit_unsealed_rows",
                   "aiagent_ops_section_up{section=\"database\"}", "aiagent_release_info"):
        assert series in body, series
    assert token not in body and get_settings().app_secret_key not in body


async def test_database_advice_endpoint_and_capacity(client, db_session):
    admin = await register_and_login(client, "ops_dba")
    await make_admin(db_session, await user_id_of(client, admin))
    advice = await client.get(f"{OPS}/database/advice", headers=admin)
    assert advice.status_code == 200, advice.text
    body = advice.json()
    for key in ("foreign_keys_without_index", "unused_indexes", "dead_tuple_bloat", "sequential_scan_heavy_tables", "statements"):
        assert key in body
    assert "available" in body["statements"]
    assert (await client.get(f"{OPS}/database/advice", headers=await register_and_login(client, "ops_dba_nope"))).status_code == 403
    summary = (await client.get(f"{OPS}/summary", headers=admin)).json()
    assert summary["capacity"]["per_api_replica_max_connections"] == 20 and "note" in summary["capacity"]

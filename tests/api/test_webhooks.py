import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from app.core.config import get_settings
from app.domain.conversations.models import Conversation, Message
from app.domain.developer.models import WebhookDelivery, WebhookEndpoint
from app.repositories.message_repository import MessageRepository
from app.services import webhook_service as ws
from app.services.notification_service import NotificationService
from tests.platform_helpers import register_and_login, user_id_of

pytestmark = pytest.mark.asyncio

URL = "https://hooks.example.com/receive"


async def _endpoint(client, h, events=("message.completed",), url=URL):
    r = await client.post(
        "/api/v1/developer/webhooks", json={"url": url, "event_types": list(events)}, headers=h
    )
    assert r.status_code == 201, r.text
    return r.json()


class Recorder:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    async def __call__(self, url, headers, body):
        self.calls.append((url, headers, body))
        return self.results.pop(0) if self.results else ws.SendResult(200, None, 5)


class _Shared:
    """Lets the worker code run on the test's transactional session (the
    default factory would use a separate connection that cannot see it)."""

    def __init__(self, session):
        self._s = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self._s

    async def __aexit__(self, *exc):
        return False


def _deliver(db_session, sender):
    return ws.deliver_due(sender, session_factory=_Shared(db_session))


OK = ws.SendResult(200, None, 5)
BAD = ws.SendResult(500, "HTTP 500", 5)


async def _make_message(db_session, user_id):
    conv = Conversation(user_id=user_id, title="t")
    db_session.add(conv)
    await db_session.flush()
    msg = Message(conversation_id=conv.id, role="assistant", content="", status="pending")
    db_session.add(msg)
    await db_session.flush()
    return msg.id


async def _force_due(db_session):
    await db_session.execute(update(WebhookDelivery).values(next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    await db_session.commit()


async def test_unsafe_urls_rejected_and_secret_shown_once(client, db_session):
    h = await register_and_login(client, "wh_a")
    for bad in ("http://hooks.example.com/x", "https://localhost/x", "https://127.0.0.1/x",
                "https://10.0.0.5/x", "https://169.254.169.254/latest", "https://user:pw@hooks.example.com/x",
                "https://hooks.example.com:8443/x"):
        r = await client.post("/api/v1/developer/webhooks", json={"url": bad, "event_types": ["*"]}, headers=h)
        assert r.status_code in (400, 422), (bad, r.status_code)
    bad_event = await client.post("/api/v1/developer/webhooks", json={"url": URL, "event_types": ["nope"]}, headers=h)
    assert bad_event.status_code in (400, 422)
    created = await _endpoint(client, h)
    assert created["secret"].startswith("whsec_")
    listed = (await client.get("/api/v1/developer/webhooks", headers=h)).json()
    assert "secret" not in listed[0] and listed[0]["secret_hint"] == created["secret_hint"]
    stored = (await db_session.execute(select(WebhookEndpoint))).scalar_one()
    assert created["secret"] not in stored.secret_encrypted


async def test_isolation_between_users(client):
    a = await register_and_login(client, "wh_iso_a")
    b = await register_and_login(client, "wh_iso_b")
    ep = await _endpoint(client, a)
    for method, path in (("delete", f"/{ep['id']}"), ("post", f"/{ep['id']}/test"),
                         ("post", f"/{ep['id']}/rotate-secret"), ("get", f"/{ep['id']}/deliveries")):
        r = await getattr(client, method)(f"/api/v1/developer/webhooks{path}", headers=b)
        assert r.status_code == 404, (method, path)
    assert (await client.get("/api/v1/developer/webhooks", headers=b)).json() == []


async def test_message_event_emitted_once_and_signed_delivery(client, db_session):
    h = await register_and_login(client, "wh_msg")
    uid = await user_id_of(client, h)
    ep = await _endpoint(client, h, events=["message.completed"])
    mid = await _make_message(db_session, uid)
    repo = MessageRepository(db_session)
    assert await repo.complete_pending(mid, "hello world")
    assert not await repo.complete_pending(mid, "again")  # no duplicate transition, no duplicate event
    await db_session.commit()
    rows = (await db_session.execute(select(WebhookDelivery))).scalars().all()
    assert len(rows) == 1 and rows[0].event_id == f"msg_{mid}_message.completed"

    rec = Recorder()
    assert await _deliver(db_session, rec) == 1
    url, headers, body = rec.calls[0]
    payload = json.loads(body)
    assert payload["type"] == "message.completed" and payload["data"]["content"] == "hello world"
    assert headers["X-Webhook-Id"] == rows[0].event_id
    assert ws.verify_signature(ep["secret"], headers["X-Webhook-Signature"], body)
    assert not ws.verify_signature("whsec_wrong", headers["X-Webhook-Signature"], body)
    assert not ws.verify_signature(ep["secret"], headers["X-Webhook-Signature"], body + b"x")
    old = ws.signature_header(ep["secret"], int(time.time()) - 3600, body)
    assert not ws.verify_signature(ep["secret"], old, body)

    await db_session.refresh(rows[0])
    assert rows[0].status == "succeeded" and rows[0].attempts == 1
    assert await _deliver(db_session, rec) == 0  # nothing left to send


async def test_unsubscribed_and_other_users_events_not_delivered(client, db_session):
    a = await register_and_login(client, "wh_sub_a")
    b = await register_and_login(client, "wh_sub_b")
    await _endpoint(client, a, events=["workflow.failed"])
    await _endpoint(client, b, events=["*"])
    uid_a = await user_id_of(client, a)
    mid = await _make_message(db_session, uid_a)
    await MessageRepository(db_session).complete_pending(mid, "x")
    await db_session.commit()
    assert (await db_session.execute(select(WebhookDelivery))).scalars().all() == []


async def test_notification_kinds_become_events(client, db_session):
    h = await register_and_login(client, "wh_notif")
    uid = await user_id_of(client, h)
    await _endpoint(client, h, events=["workflow.failed"])
    svc = NotificationService(db_session)
    await svc.notify(uid, kind="workflow.failed", title="Run failed", body="boom Bearer abcdefghijklmnop.qrs.tuv")
    await svc.notify(uid, kind="something.else", title="ignored")
    await db_session.commit()
    rows = (await db_session.execute(select(WebhookDelivery))).scalars().all()
    assert len(rows) == 1 and rows[0].event_type == "workflow.failed"
    assert "abcdefghijklmnop" not in json.dumps(rows[0].payload)


async def test_retry_backoff_then_dead_letter_and_redeliver(client, db_session, monkeypatch):
    h = await register_and_login(client, "wh_retry")
    uid = await user_id_of(client, h)
    ep = await _endpoint(client, h, events=["*"])
    monkeypatch.setattr(get_settings(), "webhook_max_attempts", 3)
    await ws.emit_event(db_session, uid, "workflow.failed", {"title": "x"})
    await db_session.commit()
    d = (await db_session.execute(select(WebhookDelivery))).scalar_one()

    rec = Recorder(BAD, BAD, BAD)
    await _deliver(db_session, rec)
    await db_session.refresh(d)
    assert d.status == "pending" and d.attempts == 1 and d.last_status_code == 500
    assert d.next_attempt_at > datetime.now(timezone.utc) + timedelta(seconds=5)
    assert await _deliver(db_session, rec) == 0  # backing off
    await _force_due(db_session)
    await _deliver(db_session, rec)
    await _force_due(db_session)
    await _deliver(db_session, rec)
    await db_session.refresh(d)
    assert d.status == "failed" and d.attempts == 3
    assert [c[1]["X-Webhook-Attempt"] for c in rec.calls] == ["1", "2", "3"]
    assert len({c[1]["X-Webhook-Id"] for c in rec.calls}) == 1  # stable id across retries

    r = await client.post(f"/api/v1/developer/webhooks/{ep['id']}/deliveries/{d.id}/redeliver", headers=h)
    assert r.status_code == 202 and r.json()["status"] == "pending"
    assert (await client.post(f"/api/v1/developer/webhooks/{ep['id']}/deliveries/{d.id}/redeliver", headers=h)).status_code == 409
    await _deliver(db_session, Recorder(OK))
    history = (await client.get(f"/api/v1/developer/webhooks/{ep['id']}/deliveries", headers=h)).json()
    assert history[0]["status"] == "succeeded"


async def test_duplicate_emit_is_idempotent(client, db_session):
    h = await register_and_login(client, "wh_idem")
    uid = await user_id_of(client, h)
    await _endpoint(client, h, events=["*"])
    assert await ws.emit_event(db_session, uid, "goal.run", {"a": 1}, event_id="evt_fixed") == 1
    assert await ws.emit_event(db_session, uid, "goal.run", {"a": 1}, event_id="evt_fixed") == 0
    await db_session.commit()
    assert len((await db_session.execute(select(WebhookDelivery))).scalars().all()) == 1


async def test_endpoint_auto_disabled_after_repeated_dead_deliveries(client, db_session, monkeypatch):
    h = await register_and_login(client, "wh_disable")
    uid = await user_id_of(client, h)
    ep = await _endpoint(client, h, events=["*"])
    s = get_settings()
    monkeypatch.setattr(s, "webhook_max_attempts", 1)
    monkeypatch.setattr(s, "webhook_disable_after_failed_deliveries", 2)
    for i in range(2):
        await ws.emit_event(db_session, uid, "goal.run", {}, event_id=f"evt_{i}")
        await db_session.commit()
        await _deliver(db_session, Recorder(BAD))
    row = (await db_session.execute(select(WebhookEndpoint))).scalar_one()
    await db_session.refresh(row)
    assert row.is_active is False and "consecutive" in row.disabled_reason
    # disabled endpoints receive nothing new; re-enabling clears the state
    assert await ws.emit_event(db_session, uid, "goal.run", {}, event_id="evt_3") == 0
    r = await client.patch(f"/api/v1/developer/webhooks/{ep['id']}", json={"is_active": True}, headers=h)
    assert r.json()["is_active"] is True and r.json()["disabled_reason"] is None


async def test_test_ping_and_secret_rotation(client, db_session):
    h = await register_and_login(client, "wh_ping")
    ep = await _endpoint(client, h)
    t = await client.post(f"/api/v1/developer/webhooks/{ep['id']}/test", headers=h)
    assert t.status_code == 202
    rec = Recorder()
    await _deliver(db_session, rec)
    _, headers, body = rec.calls[0]
    assert headers["X-Webhook-Event"] == "webhook.test" and ws.verify_signature(ep["secret"], headers["X-Webhook-Signature"], body)
    rot = (await client.post(f"/api/v1/developer/webhooks/{ep['id']}/rotate-secret", headers=h)).json()
    assert rot["secret"] != ep["secret"]
    await client.post(f"/api/v1/developer/webhooks/{ep['id']}/test", headers=h)
    rec2 = Recorder()
    await _deliver(db_session, rec2)
    _, headers2, body2 = rec2.calls[0]
    assert ws.verify_signature(rot["secret"], headers2["X-Webhook-Signature"], body2)
    assert not ws.verify_signature(ep["secret"], headers2["X-Webhook-Signature"], body2)


async def test_http_send_refuses_private_resolution(monkeypatch):
    async def fake_resolve(host):
        raise ws.BrowserPolicyError("Host resolves to a non-public address")

    monkeypatch.setattr(ws, "_resolve_public", fake_resolve)
    res = await ws.http_send("https://rebind.example.com/x", {}, b"{}")
    assert res.status_code is None and "Blocked" in res.error


async def test_api_key_cannot_manage_webhooks(client):
    h = await register_and_login(client, "wh_key")
    k = (await client.post("/api/v1/developer/keys", json={"name": "k", "scopes": ["usage:read"]}, headers=h)).json()["key"]
    r = await client.post("/api/v1/developer/webhooks", json={"url": URL, "event_types": ["*"]}, headers={"Authorization": f"Bearer {k}"})
    assert r.status_code == 403

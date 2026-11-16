import pytest
from sqlalchemy import select

from app.domain.audit.models import AuditLog
from app.domain.developer.models import ApiKey
from app.domain.extension.models import ExtensionConnection
from app.domain.memory.models import Memory
from tests.platform_helpers import create_project, fake_analyzer, register_and_login

pytestmark = pytest.mark.asyncio

PAGE = "https://news.example.com/story?session=SECRET#top"


def _bearer(key):
    return {"Authorization": f"Bearer {key}"}


async def _pair(client, headers, *, actions=None, page_content=False, browser="chrome"):
    start = await client.post("/api/v1/extension/pairing", json={"browser": browser, "device_name": "Work laptop"})
    assert start.status_code == 201, start.text
    s = start.json()
    pending = await client.post("/api/v1/extension/pairing/token", json={"device_code": s["device_code"]})
    assert pending.json()["status"] == "pending" and "key" not in pending.json()
    info = await client.get(f"/api/v1/extension/pairing/{s['user_code']}", headers=headers)
    assert info.status_code == 200 and info.json()["browser"] == browser
    body = {"approve": True, "page_content": page_content}
    if actions is not None:
        body["actions"] = actions
    assert (await client.post(f"/api/v1/extension/pairing/{s['user_code']}/decision", json=body, headers=headers)).status_code == 200
    done = await client.post("/api/v1/extension/pairing/token", json={"device_code": s["device_code"]})
    assert done.status_code == 200 and done.json()["status"] == "approved", done.text
    # the key is delivered exactly once
    again = await client.post("/api/v1/extension/pairing/token", json={"device_code": s["device_code"]})
    assert again.json()["status"] == "expired" and "key" not in again.json()
    return done.json()


def _action(action="summarize", **over):
    body = {"action": action, "url": PAGE, "context": {"title": "Story", "selected_text": "The sky is blue."},
            "consent": {"selection": True, "page_content": False}}
    body.update(over)
    return body


async def test_pairing_issues_scoped_key_and_key_cannot_manage_itself(client, db_session):
    h = await register_and_login(client, "ext_owner")
    paired = await _pair(client, h)
    key = paired["key"]
    stored = (await db_session.execute(select(ApiKey))).scalar_one()
    assert key not in stored.key_hash and set(stored.scopes) == {
        "extension:read", "extension:write", "conversations:read", "conversations:write", "executions:read"}
    st = await client.get("/api/v1/extension/status", headers=_bearer(key))
    assert st.status_code == 200 and st.json()["connected"] and st.json()["permissions"]["page_content"] is False
    # tier-2 endpoints are closed to the extension's own credential
    k = _bearer(key)
    assert (await client.get("/api/v1/extension/connections", headers=k)).status_code == 403
    assert (await client.patch(f"/api/v1/extension/connections/{paired['connection_id']}",
                               json={"page_content": True}, headers=k)).status_code == 403
    assert (await client.post("/api/v1/extension/pairing/ABCD-EFGH/decision", json={"approve": True}, headers=k)).status_code == 403
    assert (await client.get("/api/v1/memories", headers=k)).status_code == 403
    assert (await client.get("/api/v1/developer/keys", headers=k)).status_code == 403
    # a normal interactive JWT is not an extension credential
    assert (await client.get("/api/v1/extension/status", headers=h)).status_code in (401, 403)


async def test_denied_unknown_and_expired_pairings(client, db_session):
    h = await register_and_login(client, "ext_deny")
    s = (await client.post("/api/v1/extension/pairing", json={"browser": "firefox", "device_name": "FF"})).json()
    assert (await client.post(f"/api/v1/extension/pairing/{s['user_code']}/decision", json={"approve": False}, headers=h)).status_code == 200
    assert (await client.post("/api/v1/extension/pairing/token", json={"device_code": s["device_code"]})).json()["status"] == "denied"
    assert (await client.post(f"/api/v1/extension/pairing/{s['user_code']}/decision", json={"approve": True}, headers=h)).status_code == 409
    assert (await client.post("/api/v1/extension/pairing/token", json={"device_code": "x" * 43})).status_code == 404
    assert (await client.get("/api/v1/extension/pairing/ZZZZ-ZZZZ", headers=h)).status_code == 404
    assert (await client.post("/api/v1/extension/pairing", json={"browser": "safari", "device_name": "x"})).status_code == 422
    assert (await client.get(f"/api/v1/extension/pairing/{s['user_code']}")).status_code in (401, 403)


async def test_actions_chat_memory_and_audit_without_content_leak(client, db_session, monkeypatch):
    fake_analyzer(monkeypatch)
    h = await register_and_login(client, "ext_actions")
    paired = await _pair(client, h)
    k = _bearer(paired["key"])

    chat = await client.post("/api/v1/extension/actions", json=_action(
        "summarize", context={"title": "Story", "selected_text": "Key sk-abcdefghijklmnopqrstuvwx stays secret."}), headers=k)
    assert chat.status_code == 202, chat.text
    r = chat.json()
    assert r["conversation_id"] and r["message_id"] and r["redactions"] == {"api_key": 1}
    msgs = (await client.get(f"/api/v1/conversations/{r['conversation_id']}/messages", headers=k)).json()
    text = next(m["content"] for m in msgs if m["role"] == "user")
    assert "sk-abcdefghijklmnopqrstuvwx" not in text and "<untrusted_web_content>" in text
    assert "session=SECRET" not in text and "https://news.example.com/story" in text

    mem = await client.post("/api/v1/extension/actions", json=_action("save_memory", instruction="remember"), headers=k)
    assert mem.status_code == 202
    saved = (await db_session.execute(select(Memory).where(Memory.id == mem.json()["memory_id"]))).scalar_one()
    assert "The sky is blue." in saved.content and "session=SECRET" not in saved.content

    pid = await create_project(client, h, "ext_proj")
    sent = await client.post("/api/v1/extension/actions", json=_action("send_project", project_id=pid), headers=k)
    assert sent.status_code == 202 and sent.json()["project_id"] == pid
    other = await register_and_login(client, "ext_other")
    foreign = await create_project(client, other, "foreign")
    assert (await client.post("/api/v1/extension/actions", json=_action("send_project", project_id=foreign), headers=k)).status_code == 404

    entries = (await db_session.execute(select(AuditLog).where(AuditLog.action == "extension.action"))).scalars().all()
    assert len(entries) == 3
    dump = str([e.details for e in entries])
    assert "sky is blue" not in dump and "SECRET" not in dump
    activity = await client.get(f"/api/v1/extension/connections/{paired['connection_id']}/activity", headers=h)
    assert activity.status_code == 200 and {a["action"] for a in activity.json()} >= {"extension.connected", "extension.action"}
    # cross-user isolation of connection management
    assert (await client.get(f"/api/v1/extension/connections/{paired['connection_id']}/activity", headers=other)).status_code == 404
    assert (await client.delete(f"/api/v1/extension/connections/{paired['connection_id']}", headers=other)).status_code == 404


async def test_consent_permissions_and_domain_rules_enforced_server_side(client, db_session, monkeypatch):
    fake_analyzer(monkeypatch)
    h = await register_and_login(client, "ext_consent")
    paired = await _pair(client, h, actions=["summarize", "save_memory"], page_content=False)
    k = _bearer(paired["key"])
    cid = paired["connection_id"]

    # action not granted
    assert (await client.post("/api/v1/extension/actions", json=_action("research"), headers=k)).status_code == 403
    # selection without explicit consent
    assert (await client.post("/api/v1/extension/actions", json=_action(consent={"selection": False}), headers=k)).status_code == 403
    # page content not permitted on this connection, even with consent
    page = _action(context={"title": "t", "page_content": "body text"}, consent={"selection": False, "page_content": True})
    assert (await client.post("/api/v1/extension/actions", json=page, headers=k)).status_code == 403
    # non-web pages never accepted
    assert (await client.post("/api/v1/extension/actions", json=_action(url="file:///etc/passwd"), headers=k)).status_code == 422

    # user grants page content + blocks a domain from the platform
    patched = await client.patch(f"/api/v1/extension/connections/{cid}", json={
        "page_content": True, "domain_rules": {"Example.com": "block", "ok.example.com": "allow"}}, headers=h)
    assert patched.status_code == 200 and patched.json()["domain_rules"] == {"example.com": "block", "ok.example.com": "allow"}
    assert (await client.post("/api/v1/extension/actions", json=_action(), headers=k)).status_code == 403
    ok = _action(url="https://ok.example.com/p", context={"title": "t", "page_content": "body text"},
                 consent={"selection": False, "page_content": True})
    assert (await client.post("/api/v1/extension/actions", json=ok, headers=k)).status_code == 202
    assert (await client.patch(f"/api/v1/extension/connections/{cid}", json={"domain_rules": {"https://x": "block"}}, headers=h)).status_code == 422

    denied = (await db_session.execute(select(AuditLog).where(AuditLog.action == "extension.action_denied"))).scalars().all()
    assert {d.details["reason"] for d in denied} >= {
        "action_not_permitted", "selection_consent_missing", "page_content_not_permitted", "domain_blocked"}


async def test_revocation_cuts_access_immediately(client, db_session):
    h = await register_and_login(client, "ext_revoke")
    paired = await _pair(client, h)
    k = _bearer(paired["key"])
    assert (await client.get("/api/v1/extension/status", headers=k)).status_code == 200
    assert (await client.delete(f"/api/v1/extension/connections/{paired['connection_id']}", headers=h)).status_code == 204
    assert (await client.get("/api/v1/extension/status", headers=k)).status_code == 401
    conn = (await client.get("/api/v1/extension/connections", headers=h)).json()
    assert conn[0]["status"] == "revoked" and conn[0]["revoked_at"]
    audit = (await db_session.execute(select(AuditLog.action).where(AuditLog.action == "extension.revoked"))).scalars().all()
    assert audit == ["extension.revoked"]
    assert (await client.patch(f"/api/v1/extension/connections/{paired['connection_id']}", json={"page_content": True}, headers=h)).status_code == 409


async def test_research_action_and_task_feed(client, db_session, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "research_search_provider", "searxng")
    monkeypatch.setattr(get_settings(), "research_search_url", "http://search.invalid")
    h = await register_and_login(client, "ext_research")
    paired = await _pair(client, h)
    k = _bearer(paired["key"])
    res = await client.post("/api/v1/extension/actions", json=_action("research"), headers=k)
    assert res.status_code == 202, res.text
    feed = await client.get("/api/v1/extension/tasks", headers=k)
    assert feed.status_code == 200
    assert any(i["kind"] == "research" and i["id"] == res.json()["research_id"] for i in feed.json()["items"])
    assert feed.json()["pending_approvals"] == 0


async def test_extension_can_disconnect_itself(client, db_session):
    h = await register_and_login(client, "ext_selfdisc")
    paired = await _pair(client, h)
    k = _bearer(paired["key"])
    assert (await client.delete("/api/v1/extension/status", headers=k)).status_code == 204
    assert (await client.get("/api/v1/extension/status", headers=k)).status_code == 401
    assert (await client.get("/api/v1/extension/connections", headers=h)).json()[0]["status"] == "revoked"

"""Browser automation through the real API, repository and finalizer. The
browser container itself is not started (it needs Docker, the Playwright
image and an egress network); a finished run is simulated by writing the
driver's result document to the sandbox row, exactly where the worker does."""
import json

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.database.session import new_worker_session_context
from app.domain.browser.models import BrowserSession
from app.domain.sandbox.models import Sandbox
from app.services.browser_finalize import RESULT_MARKER, finalize_browser_sandbox
from app.services.browser_service import BrowserService
from app.tools.base import ToolContext
from app.tools.browser_tool import BrowserTool
from tests.platform_helpers import create_project, register_and_login, user_id_of

ELEMENTS = [
    {"ref": "e0-aaaa", "tag": "input", "type": "text", "name": "q", "in_form": True, "form_method": "get", "x": 1, "y": 2, "w": 3, "h": 4},
    {"ref": "e1-bbbb", "tag": "button", "type": "submit", "text": "Buy now", "is_submit": True, "in_form": True, "form_method": "post"},
    {"ref": "e2-cccc", "tag": "a", "text": "Docs", "href": "https://example.com/docs"},
]
SHOT = b"\xff\xd8\xff\xe0fakejpeg"


@pytest.fixture(autouse=True)
def browser_on(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "browser_enabled", True)
    monkeypatch.setattr(s, "browser_network", "browser-egress")
    monkeypatch.setattr(s, "browser_allowed_domains", "")
    monkeypatch.setattr(s, "browser_max_concurrent_per_user", 5)


def _result(**over):
    import base64
    doc = {
        "ok": True, "steps": [{"action": "navigate", "ok": True, "detail": "opened"}], "violations": [],
        "url": "https://example.com/start", "page": {"title": "Shop", "text": "Hello shop"}, "elements": ELEMENTS,
        "screenshot_b64": base64.b64encode(SHOT).decode(),
        "storage_state": {"cookies": [{"name": "sid", "value": "cookie-secret-123"}], "origins": []},
    }
    doc.update(over)
    return doc


async def _finish(session, sandbox_id, doc, status="completed"):
    row = await session.get(Sandbox, sandbox_id)
    row.status = status
    row.stdout = "driver noise\n" + RESULT_MARKER + json.dumps(doc) + "\n" if doc is not None else ""
    await session.commit()
    await finalize_browser_sandbox(sandbox_id)


async def _setup(client, name):
    h = await register_and_login(client, name)
    pid = await create_project(client, h, name)
    resp = await client.post("/api/v1/browser/sessions", json={"project_id": pid, "name": "s"}, headers=h)
    assert resp.status_code == 201, resp.text
    return h, pid, resp.json()


async def test_full_flow_state_isolation_and_scrubbing(independent_session_client, independent_session):
    client, db = independent_session_client, independent_session
    h, pid, sess = await _setup(client, "br_a")
    other = await register_and_login(client, "br_b")
    assert (await client.get(f"/api/v1/browser/sessions/{sess['id']}", headers=other)).status_code == 404
    assert (await client.post("/api/v1/browser/sessions", json={"project_id": pid}, headers=other)).status_code == 404
    assert "storage_state_enc" not in sess and "last_elements" not in sess

    steps = {"steps": [{"action": "navigate", "url": "https://example.com/start"}]}
    bad = await client.post(f"/api/v1/browser/sessions/{sess['id']}/actions",
                            json={"steps": [{"action": "navigate", "url": "https://127.0.0.1/"}]}, headers=h)
    assert bad.status_code == 422, bad.text
    resp = await client.post(f"/api/v1/browser/sessions/{sess['id']}/actions", json=steps, headers=h)
    assert resp.status_code == 202, resp.text
    action = resp.json()
    again = await client.post(f"/api/v1/browser/sessions/{sess['id']}/actions", json=steps, headers=h)
    assert again.status_code == 409  # one running action per session

    sandbox = await db.get(Sandbox, action["sandbox_id"])
    assert sandbox.runtime == "browser" and "cookie" not in json.dumps(sandbox.files)
    await _finish(db, sandbox.id, _result())

    done = (await client.get(f"/api/v1/browser/actions/{action['id']}", headers=h)).json()
    assert done["status"] == "completed" and done["url"] == "https://example.com/start" and done["has_screenshot"]
    assert done["page_text"] == "Hello shop" and len(done["elements"]) == 3
    shot = await client.get(f"/api/v1/browser/actions/{action['id']}/screenshot", headers=h)
    assert shot.status_code == 200 and shot.content == SHOT and shot.headers["cache-control"] == "private, no-store"
    assert (await client.get(f"/api/v1/browser/actions/{action['id']}/screenshot", headers=other)).status_code == 404
    assert (await client.get(f"/api/v1/browser/actions/{action['id']}", headers=other)).status_code == 404
    assert (await client.post(f"/api/v1/browser/actions/{action['id']}/cancel", headers=other)).status_code == 404

    await db.rollback()
    row = (await db.execute(select(Sandbox).where(Sandbox.id == sandbox.id).execution_options(populate_existing=True))).scalar_one()
    assert "cookie-secret" not in (row.stdout or "") and "browser action" in row.stdout  # scrubbed
    stored = (await db.execute(select(BrowserSession.storage_state_enc).where(BrowserSession.id == sess["id"]))).scalar_one()
    assert stored and "cookie-secret" not in stored  # encrypted at rest

    # Sensitive step: refused without confirmation, accepted with it; history keeps no typed secrets.
    click = {"steps": [{"action": "click", "ref": "e1-bbbb"}]}
    refused = await client.post(f"/api/v1/browser/sessions/{sess['id']}/actions", json=click, headers=h)
    assert refused.status_code == 409 and "Confirmation required" in refused.text
    ok = await client.post(f"/api/v1/browser/sessions/{sess['id']}/actions", json={**click, "confirmed": True}, headers=h)
    assert ok.status_code == 202 and ok.json()["sensitive_category"] == "submission"
    unknown = await client.post(f"/api/v1/browser/sessions/{sess['id']}/actions",
                                json={"steps": [{"action": "click", "ref": "e9-zzzz"}]}, headers=h)
    assert unknown.status_code == 422

    # Cancel terminates the sandbox and records the action as cancelled.
    cancelled = await client.post(f"/api/v1/browser/actions/{ok.json()['id']}/cancel", headers=h)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    listing = await client.get(f"/api/v1/browser/sessions/{sess['id']}/actions", headers=h)
    assert [a["id"] for a in listing.json()][0] == ok.json()["id"]


async def test_policy_violation_is_blocked_and_never_persisted(independent_session_client, independent_session):
    client, db = independent_session_client, independent_session
    h, _, sess = await _setup(client, "br_viol")
    resp = await client.post(f"/api/v1/browser/sessions/{sess['id']}/actions",
                             json={"steps": [{"action": "navigate", "url": "https://example.com/"}]}, headers=h)
    bad = _result(ok=False, error_code="policy_violation", error="blocked",
                  violations=["That address is not a public internet address. (https://10.0.0.1/)"])
    await _finish(db, resp.json()["sandbox_id"], bad)
    done = (await client.get(f"/api/v1/browser/actions/{resp.json()['id']}", headers=h)).json()
    assert done["status"] == "blocked" and done["violations"] and done["url"] is None and not done["has_screenshot"]
    session_row = (await client.get(f"/api/v1/browser/sessions/{sess['id']}", headers=h)).json()
    assert session_row["current_url"] is None


async def test_timeout_and_missing_result_fail_safely(independent_session_client, independent_session):
    client, db = independent_session_client, independent_session
    h, _, sess = await _setup(client, "br_to")
    resp = await client.post(f"/api/v1/browser/sessions/{sess['id']}/actions",
                             json={"steps": [{"action": "navigate", "url": "https://example.com/"}]}, headers=h)
    await _finish(db, resp.json()["sandbox_id"], None, status="timed_out")
    done = (await client.get(f"/api/v1/browser/actions/{resp.json()['id']}", headers=h)).json()
    assert done["status"] == "timed_out"
    resp2 = await client.post(f"/api/v1/browser/sessions/{sess['id']}/actions",
                              json={"steps": [{"action": "navigate", "url": "https://example.com/"}]}, headers=h)
    await _finish(db, resp2.json()["sandbox_id"], None, status="completed")
    assert (await client.get(f"/api/v1/browser/actions/{resp2.json()['id']}", headers=h)).json()["status"] == "failed"


async def test_disabled_deployment_and_close_wipes_state(independent_session_client, independent_session, monkeypatch):
    client, db = independent_session_client, independent_session
    h, _, sess = await _setup(client, "br_close")
    closed = await client.delete(f"/api/v1/browser/sessions/{sess['id']}", headers=h)
    assert closed.status_code == 200 and closed.json()["status"] == "closed"
    refused = await client.post(f"/api/v1/browser/sessions/{sess['id']}/actions",
                                json={"steps": [{"action": "navigate", "url": "https://example.com/"}]}, headers=h)
    assert refused.status_code == 409
    monkeypatch.setattr(get_settings(), "browser_network", "")
    off = await client.post("/api/v1/browser/sessions", json={"project_id": 1}, headers=h)
    assert off.status_code == 409


async def test_agent_scope_isolation_and_tool_approval(independent_session_client, independent_session):
    client, db = independent_session_client, independent_session
    h, pid, user_session = await _setup(client, "br_scope")
    uid = await user_id_of(client, h)
    ctx = ToolContext(user_id=uid, project_id=pid, conversation_id=1, browser_scope="conv:1")
    ctx_other = ToolContext(user_id=uid, project_id=pid, conversation_id=2, browser_scope="conv:2")
    tool = BrowserTool()
    async with new_worker_session_context() as s:
        svc = BrowserService(s)
        mine = await svc.agent_session(uid, pid, "conv:1")
        other = await svc.agent_session(uid, pid, "conv:2")
        assert mine.id != other.id and mine.scope_key == "conv:1"
        # An agent cannot reach the user's unscoped session, nor another task's session.
        with pytest.raises(NotFoundError):
            await svc.get_session(uid, user_session["id"], scope_key="conv:1")
        with pytest.raises(NotFoundError):
            await svc.get_session(uid, mine.id, scope_key="conv:2")
        with pytest.raises(NotFoundError):
            await svc.submit(uid, user_session["id"], [{"action": "navigate", "url": "https://example.com/"}], "agent")
        mine.current_url, mine.last_elements = "https://example.com/start", ELEMENTS
        await s.commit()
    assert not await tool.approval_needed({"steps": [{"action": "click", "ref": "e2-cccc"}]}, ctx)
    assert not await tool.approval_needed({"steps": [{"action": "navigate", "url": "https://example.com/x"}]}, ctx)
    assert await tool.approval_needed({"steps": [{"action": "click", "ref": "e1-bbbb"}]}, ctx)
    summary = await tool.approval_summary({"steps": [{"action": "click", "ref": "e1-bbbb"}]}, ctx)
    assert summary["sensitive"] == ["submission"] and "Buy now" in summary["steps"][0]
    # The other task's session has no refs: nothing to approve, and execute refuses sensitive/unknown steps.
    assert not await tool.approval_needed({"steps": [{"action": "click", "ref": "e1-bbbb"}]}, ctx_other)
    from app.tools.base import ToolExecutionError
    with pytest.raises(ToolExecutionError):
        await tool.execute({"steps": [{"action": "click", "ref": "e1-bbbb"}]}, ctx)  # not approved
    with pytest.raises(ToolExecutionError):
        await tool.execute({"steps": [{"action": "navigate", "url": "https://example.com/"}]}, ToolContext(user_id=uid))

"""Reconciliation of uncertain operations against isolated test services:

* an integration whose manifest declares a request-id header and a
  provider-native operation lookup, served by a stateful fake provider at
  the connector's HTTP seam (``safe_http.request``) -- it applies writes,
  loses answers, and answers lookups from what it actually applied;
* the browser tool, whose outcome lives in the browser worker's own
  ``browser_actions`` rows (real rows in the isolated test database).

Neither path ever re-sends or re-runs the original action.
"""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.core.exceptions import ValidationAppError
from app.domain.browser.models import BrowserAction, BrowserSession
from app.domain.tool_operations.models import ToolOperation
from app.domain.workflows.models import WorkflowRun
from app.marketplace import safe_http
from app.marketplace.manifest import validate_package
from app.tools.base import ToolContext
from app.tools.idempotency import seal_arguments
from tests.api.test_integration_agent_tools import SECRET, _ledger_executor
from tests.api.test_marketplace_ecosystem import (
    INTEGRATION_CAPS, INTEGRATION_CONTENT, _install, _listing, _people, _publish,
)
from tests.platform_helpers import create_project, register_and_login, user_id_of

pytestmark = pytest.mark.asyncio

LOOKUP_CONTENT = {**INTEGRATION_CONTENT, "request_id_header": "X-Request-Id",
                  "operation_lookup_path": "/requests/{key}"}


class Provider:
    """A stateful external service: records applied writes by request id;
    can lose the answer after applying, or never receive the write."""

    def __init__(self):
        self.applied: dict[str, object] = {}
        self.writes: list[str | None] = []
        self.lookups: list[str] = []
        self.reaches = True
        self.lookup_status: int | None = None

    async def __call__(self, method, url, *, headers=None, form=None, json_body=None):
        headers = headers or {}
        assert headers.get("X-Api-Key") == SECRET
        if method == "GET" and "/requests/" in url:
            key = url.rsplit("/", 1)[1]
            self.lookups.append(key)
            if self.lookup_status is not None:
                return safe_http.HttpResult(self.lookup_status, "unavailable")
            if key in self.applied:
                return safe_http.HttpResult(200, json.dumps({"request_id": key, "state": "applied"}))
            return safe_http.HttpResult(404, '{"error": "unknown request"}')
        rid = headers.get("X-Request-Id")
        self.writes.append(rid)
        if self.reaches:
            self.applied[rid] = json_body
        raise safe_http.ConnectorHttpError("The service did not answer the request", sent=True)


async def _lookup_integration(client, db_session, monkeypatch, provider):
    pub, _other, buyer, admin = await _people(client, db_session)
    monkeypatch.setattr(safe_http, "request", provider)
    lid = (await _listing(client, pub, slug="svc-lookup", kind="integration"))["id"]
    await _publish(client, pub, admin, lid, content=LOOKUP_CONTENT, caps=INTEGRATION_CAPS)
    iid = (await _install(client, buyer, lid, caps=INTEGRATION_CAPS))["id"]
    r = await client.put(f"/api/v1/integrations/{iid}/credentials", json={"api_key": SECRET}, headers=buyer)
    assert r.status_code == 200
    return buyer, iid, await user_id_of(client, buyer)


async def _uncertain_write(db_session, uid, iid, name) -> tuple[int, str]:
    args = {"install_id": iid, "method": "POST", "path": "/items", "body": {"name": name}}
    out = await (await _ledger_executor(db_session, uid, 0)).execute("integration_call", args)
    assert out.operation_status == "uncertain", out.output
    op_id = int(out.output.split("(operation ")[1].split(")")[0])
    ref = (await db_session.execute(text("SELECT reference FROM tool_operations WHERE id = :i"), {"i": op_id})).scalar()
    await db_session.rollback()
    return op_id, ref["request_id"]


async def test_integration_lookup_verifies_an_applied_write_without_resending(
    independent_session_client, independent_session, monkeypatch
):
    client, db = independent_session_client, independent_session
    provider = Provider()
    buyer, iid, uid = await _lookup_integration(client, db, monkeypatch, provider)
    op, rid = await _uncertain_write(db, uid, iid, "applied")
    assert provider.writes == [rid] and len(rid) == 64 and rid in provider.applied

    r = await client.post(f"/api/v1/tool-operations/{op}/reconcile", headers=buyer)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "completed" and body["resolution_kind"] == "verified"
    assert body["reference"] == {"request_id": rid}
    (d,) = body["decisions"]
    assert d["verified"] and d["outcome"] == "applied" and "lookup HTTP 200" in d["evidence"]["result_excerpt"]
    assert provider.lookups == [rid] and provider.writes == [rid]  # looked up, never re-sent
    # The run replays the verified result.
    again = await (await _ledger_executor(db, uid, 1)).execute(
        "integration_call", {"install_id": iid, "method": "POST", "path": "/items", "body": {"name": "applied"}})
    assert again.replayed and provider.writes == [rid]


async def test_integration_lookup_verifies_a_write_that_never_arrived(
    independent_session_client, independent_session, monkeypatch
):
    client, db = independent_session_client, independent_session
    provider = Provider()
    provider.reaches = False
    buyer, iid, uid = await _lookup_integration(client, db, monkeypatch, provider)
    op, rid = await _uncertain_write(db, uid, iid, "lost")
    body = (await client.post(f"/api/v1/tool-operations/{op}/reconcile", headers=buyer)).json()
    assert body["status"] == "failed" and body["resolution"] == "reconciled_not_executed"
    assert body["decisions"][0]["outcome"] == "not_applied" and body["decisions"][0]["verified"]
    assert provider.writes == [rid]


async def test_integration_lookup_that_cannot_answer_keeps_it_uncertain(
    independent_session_client, independent_session, monkeypatch
):
    client, db = independent_session_client, independent_session
    provider = Provider()
    buyer, iid, uid = await _lookup_integration(client, db, monkeypatch, provider)
    op, _rid = await _uncertain_write(db, uid, iid, "maybe")
    provider.lookup_status = 503
    body = (await client.post(f"/api/v1/tool-operations/{op}/reconcile", headers=buyer)).json()
    assert body["status"] == "uncertain"
    assert body["decisions"][0]["outcome"] == "unresolved" and not body["decisions"][0]["verified"]
    # The owner can still decide.
    r = await client.post(f"/api/v1/tool-operations/{op}/resolve", json={"outcome": "confirmed_applied"}, headers=buyer)
    assert r.json()["resolution_kind"] == "owner_confirmed"
    assert len(provider.writes) == 1


async def test_automatic_reconciliation_uses_the_provider_lookup(
    independent_session_client, independent_session, monkeypatch
):
    client, db = independent_session_client, independent_session
    provider = Provider()
    buyer, iid, uid = await _lookup_integration(client, db, monkeypatch, provider)
    op, rid = await _uncertain_write(db, uid, iid, "auto")
    args = {"install_id": iid, "method": "POST", "path": "/items", "body": {"name": "auto"}}
    out = await (await _ledger_executor(db, uid, 1)).execute("integration_call", args)
    assert out.success and provider.writes == [rid] and provider.lookups == [rid]
    body = (await client.get(f"/api/v1/tool-operations/{op}", headers=buyer)).json()
    assert body["decisions"][0]["evidence"]["trigger"] == "automatic" and body["resolution_kind"] == "verified"


async def test_lookup_manifest_fields_are_validated():
    ok = validate_package("integration", LOOKUP_CONTENT, INTEGRATION_CAPS, "0.1.0")["content"]
    assert ok["operation_lookup_path"] == "/requests/{key}" and ok["request_id_header"] == "X-Request-Id"
    plain = validate_package("integration", INTEGRATION_CONTENT, INTEGRATION_CAPS, "0.1.0")["content"]
    assert "operation_lookup_path" not in plain and "request_id_header" not in plain
    bad = (
        {**INTEGRATION_CONTENT, "operation_lookup_path": "/requests/{key}"},  # no key is ever sent
        {**LOOKUP_CONTENT, "operation_lookup_path": "/requests"},
        {**LOOKUP_CONTENT, "operation_lookup_path": "/r/{key}/{key}"},
        {**LOOKUP_CONTENT, "operation_lookup_path": "/r/../{key}"},
        {**LOOKUP_CONTENT, "operation_lookup_path": "//evil/{key}"},
        {**LOOKUP_CONTENT, "request_id_header": "Authorization"},
        {**LOOKUP_CONTENT, "request_id_header": "X-Api-Key"},
    )
    for content in bad:
        with pytest.raises(ValidationAppError):
            validate_package("integration", content, INTEGRATION_CAPS, "0.1.0")


# --- browser ------------------------------------------------------------------------------


async def _browser_op(client, db, name, *, status, owner_of_action=None):
    headers = await register_and_login(client, name)
    uid = await user_id_of(client, headers)
    project = await create_project(client, headers, f"{name}-p")
    run = WorkflowRun(user_id=uid, trigger="goal", definition={}, status="running", input="")
    db.add(run)
    await db.flush()
    scope = f"wfrun:{run.id}"
    action_owner = owner_of_action or uid
    session_row = BrowserSession(owner_id=action_owner, project_id=project, scope_key=scope, name="agent",
                                 expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
    db.add(session_row)
    await db.flush()
    action = BrowserAction(session_id=session_row.id, owner_id=action_owner, requested_by="agent", status=status,
                           steps=[{"action": "click", "ref": "e1"}],
                           results=[{"action": "click", "ok": True, "detail": "submitted order form"}],
                           url="https://shop.example/thanks", title="Thank you")
    db.add(action)
    await db.flush()
    args = {"steps": [{"action": "click", "ref": "e1"}]}
    op = ToolOperation(
        user_id=uid, workflow_run_id=run.id, step_key="s1", tool_id="browser", operation_key=f"k-{name}",
        arguments_digest="d", ordinal=0, status="uncertain", side_effect="external", attempt=0, tries=1,
        summary=args, reference={"browser_action_id": action.id}, error="interrupted",
        arguments_sealed=seal_arguments(args, ToolContext(user_id=uid, project_id=project, browser_scope=scope)),
    )
    db.add(op)
    await db.commit()
    return headers, op.id


async def test_browser_reconciliation_reads_the_worker_recorded_outcome(independent_session_client, independent_session):
    client, db = independent_session_client, independent_session
    headers, op = await _browser_op(client, db, "brw_done", status="completed")
    r = await client.post(f"/api/v1/tool-operations/{op}/reconcile", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "completed" and body["resolution_kind"] == "verified"
    excerpt = body["decisions"][0]["evidence"]["result_excerpt"]
    assert "completed" in excerpt and "submitted order form" in excerpt


async def test_browser_action_still_running_stays_uncertain(independent_session_client, independent_session,
                                                           monkeypatch):
    client, db = independent_session_client, independent_session
    monkeypatch.setattr(get_settings(), "browser_wait_seconds", 0.2)
    headers, op = await _browser_op(client, db, "brw_open", status="running")
    body = (await client.post(f"/api/v1/tool-operations/{op}/reconcile", headers=headers)).json()
    assert body["status"] == "uncertain" and body["decisions"][0]["outcome"] == "unresolved"


async def test_browser_reconciliation_cannot_read_another_users_action(independent_session_client,
                                                                      independent_session):
    client, db = independent_session_client, independent_session
    other = await register_and_login(client, "brw_victim")
    victim = await user_id_of(client, other)
    headers, op = await _browser_op(client, db, "brw_forged", status="completed", owner_of_action=victim)
    body = (await client.post(f"/api/v1/tool-operations/{op}/reconcile", headers=headers)).json()
    assert body["status"] == "uncertain" and body["decisions"][0]["outcome"] == "unresolved"
    assert "submitted order form" not in json.dumps(body)

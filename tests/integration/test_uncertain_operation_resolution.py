"""Uncertain-operation reconciliation and owner resolution
(app/services/tool_operation_service.py, app/tools/idempotency.py) against
real PostgreSQL and Redis (the isolated test DB):

* owner-only access (cross-user 404 on read, resolve and reconcile);
* explicit outcomes confirmed_applied / confirmed_not_applied / unresolved;
* concurrent and conflicting resolutions (exactly one wins; the database
  refuses a second final decision for the same episode);
* duplicate requests (same Idempotency-Key) answered from the first;
* the decision history and the audit trail;
* verified reconciliation (owner-triggered and automatic) kept distinct
  from owner assertions; unknown outcomes stay uncertain;
* irreversibility of a final decision;
* owner notification exactly once per uncertainty episode, through the
  notification preferences.

External systems are in-process fakes: ``ExternalSystem`` below, the
browser worker's own ``browser_actions`` rows in the test database, and a
stateful provider behind the connector's HTTP seam (``safe_http.request``).
No real external service is called.
"""
import asyncio

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ConflictError
from app.database.session import get_session_factory
from app.domain.tool_operations.models import ToolOperation, ToolOperationDecision
from app.services import tool_operation_service
from app.services.tool_operation_service import ToolOperationService
from app.tools import idempotency
from app.tools.base import Tool, ToolOutcomeUncertain
from tests.integration.test_tool_idempotency import ExternalSystem, FakeTool, _executor, _run
from tests.platform_helpers import register_and_login, user_id_of

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(idempotency, "TAKEOVER_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(idempotency, "_POLL_SECONDS", 0.05)


class PlainTool(FakeTool):
    """A side-effecting tool with no way to check the external system."""

    reconcile = Tool.reconcile


def _use_tool(monkeypatch, tool):
    """Makes ``tool`` the registry entry the service reconciles with."""
    monkeypatch.setattr(tool_operation_service, "_lookup_tool", lambda tool_id: tool if tool_id == tool.id else None)


async def _uncertain_op(tool, uid, run_id, item="a", *, reconcilable_effect=False) -> int:
    """One external call whose answer never arrived: recorded uncertain."""
    if reconcilable_effect:
        # The effect happens, the answer is lost (as a timeout after sending).
        tool.die_after_effect = False

        original = tool.execute

        async def applied_then_lost(arguments, *args):
            await original(arguments, *args)
            raise ToolOutcomeUncertain("sent; no answer")

        tool.execute = applied_then_lost
        out = await _executor(tool, uid, run_id).execute(tool.id, {"item": item})
        tool.execute = original
    else:
        tool.fail_next = [ToolOutcomeUncertain("sent; no answer")]
        out = await _executor(tool, uid, run_id).execute(tool.id, {"item": item})
    assert out.operation_status == "uncertain"
    return _op_id(out)


def _op_id(out) -> int:
    return int(out.output.split("(operation ")[1].split(")")[0])


async def _owner(client, session, name):
    headers = await register_and_login(client, name)
    uid = await user_id_of(client, headers)
    return headers, uid, await _run(session, uid)


async def _decisions(session, op_id):
    rows = list((await session.execute(
        select(ToolOperationDecision).where(ToolOperationDecision.operation_id == op_id)
        .order_by(ToolOperationDecision.id))).scalars())
    session.expunge_all()
    await session.rollback()
    return rows


async def _audits(session, op_id):
    rows = (await session.execute(text(
        "SELECT action, details FROM audit_logs WHERE resource_type = 'tool_operation' AND resource_id = :r "
        "ORDER BY id"), {"r": str(op_id)})).all()
    await session.rollback()
    return rows


async def _notifications(session, uid):
    rows = (await session.execute(text(
        "SELECT kind, resource_type, resource_id, title FROM notifications WHERE user_id = :u ORDER BY id"),
        {"u": uid})).all()
    await session.rollback()
    return rows


# --- access control ---------------------------------------------------------------------


async def test_only_the_owner_can_read_resolve_or_reconcile(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers, uid, run_id = await _owner(client, session, "unc_owner")
    other = await register_and_login(client, "unc_other")
    op = await _uncertain_op(FakeTool(ExternalSystem()), uid, run_id)

    for method, path, body in (
        ("GET", f"/api/v1/tool-operations/{op}", None),
        ("POST", f"/api/v1/tool-operations/{op}/resolve", {"outcome": "confirmed_applied"}),
        ("POST", f"/api/v1/tool-operations/{op}/reconcile", None),
    ):
        r = await client.request(method, path, json=body, headers=other)
        assert r.status_code == 404, (path, r.text)
    assert (await client.get(f"/api/v1/tool-operations/{op}")).status_code == 401
    # Nothing changed, nothing was recorded for the other user.
    detail = (await client.get(f"/api/v1/tool-operations/{op}", headers=headers)).json()
    assert detail["status"] == "uncertain" and detail["decisions"] == []
    assert "arguments_sealed" not in detail and "operation_key" not in detail
    # Not reachable with an API key (interactive login only).
    from app.core.api_scopes import required_scope
    assert required_scope("POST", f"/api/v1/tool-operations/{op}/resolve") is None


# --- outcomes, history, audit, irreversibility --------------------------------------------


async def test_unresolved_then_confirmed_with_history_and_audit(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers, uid, run_id = await _owner(client, session, "unc_hist")
    world = ExternalSystem()
    tool = FakeTool(world)
    op = await _uncertain_op(tool, uid, run_id)

    detail = (await client.get(f"/api/v1/tool-operations/{op}", headers=headers)).json()
    assert detail["error"] == "sent; no answer" and detail["uncertain_at"] is not None
    assert detail["summary"] == {"item": "a"} and detail["resolution_kind"] is None

    r = await client.post(f"/api/v1/tool-operations/{op}/resolve",
                          json={"outcome": "unresolved", "note": "vendor support ticket open"}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "uncertain" and [d["outcome"] for d in body["decisions"]] == ["unresolved"]
    assert body["decisions"][0]["actor"] == "owner" and body["decisions"][0]["verified"] is False

    # Still never repeated: a re-dispatch does not call the tool.
    calls = tool.calls
    again = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert again.operation_status == "uncertain" and tool.calls == calls

    r = await client.post(f"/api/v1/tool-operations/{op}/resolve",
                          json={"outcome": "confirmed_applied", "note": "seen in vendor dashboard"}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "completed" and body["resolution"] == "user_confirmed_completed"
    assert body["resolution_kind"] == "owner_confirmed"
    assert [(d["actor"], d["outcome"], d["verified"]) for d in body["decisions"]] == [
        ("owner", "unresolved", False), ("owner", "applied", False)]

    # Irreversible: neither another decision nor a reconciliation changes it.
    for outcome in ("confirmed_not_applied", "confirmed_applied", "unresolved"):
        r = await client.post(f"/api/v1/tool-operations/{op}/resolve", json={"outcome": outcome}, headers=headers)
        assert r.status_code == 409
    assert (await client.post(f"/api/v1/tool-operations/{op}/reconcile", headers=headers)).status_code == 409

    audits = await _audits(session, op)
    assert [a.action for a in audits] == ["tool_operation.resolved", "tool_operation.resolved"]
    assert [a.details["outcome"] for a in audits] == ["unresolved", "applied"]
    assert audits[1].details["note"] == "seen in vendor dashboard" and audits[1].details["verified"] is False
    assert audits[1].details["decision_id"] == body["decisions"][1]["id"]

    # The run replays the owner's confirmation instead of repeating the call.
    replay = await _executor(tool, uid, run_id, attempt=2).execute("fake_post", {"item": "a"})
    assert replay.replayed and tool.calls == calls


async def test_confirmed_not_applied_allows_a_rerun_and_a_new_episode(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers, uid, run_id = await _owner(client, session, "unc_rerun")
    tool = FakeTool(ExternalSystem())
    op = await _uncertain_op(tool, uid, run_id)
    r = await client.post(f"/api/v1/tool-operations/{op}/resolve", json={"outcome": "confirmed_not_applied"},
                          headers=headers)
    assert r.status_code == 200 and r.json()["status"] == "failed"
    # The re-run performs it; if it is lost again, that is a NEW episode the
    # owner can decide again (the first decision stays in the history).
    tool.fail_next = [ToolOutcomeUncertain("lost again")]
    out = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    assert out.operation_status == "uncertain"
    r = await client.post(f"/api/v1/tool-operations/{op}/resolve", json={"outcome": "confirmed_applied"},
                          headers=headers)
    assert r.status_code == 200, r.text
    assert [(d["outcome"], d["episode"]) for d in r.json()["decisions"]] == [("not_applied", 1), ("applied", 2)]


# --- duplicates and concurrency -------------------------------------------------------


async def test_duplicate_request_is_answered_once_and_a_reused_key_is_refused(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers, uid, run_id = await _owner(client, session, "unc_dup")
    op = await _uncertain_op(FakeTool(ExternalSystem()), uid, run_id)
    key = {**headers, "Idempotency-Key": "resolve-op-key-0001"}

    first = await client.post(f"/api/v1/tool-operations/{op}/resolve", json={"outcome": "confirmed_applied"}, headers=key)
    second = await client.post(f"/api/v1/tool-operations/{op}/resolve", json={"outcome": "confirmed_applied"}, headers=key)
    assert first.status_code == second.status_code == 200
    assert first.json()["decisions"] == second.json()["decisions"]
    assert len(await _decisions(session, op)) == 1
    assert len(await _audits(session, op)) == 1  # the retry recorded nothing new

    conflicting = await client.post(f"/api/v1/tool-operations/{op}/resolve",
                                    json={"outcome": "confirmed_not_applied"}, headers=key)
    assert conflicting.status_code == 409


async def test_concurrent_identical_requests_record_one_decision(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers, uid, run_id = await _owner(client, session, "unc_race_same")
    op = await _uncertain_op(FakeTool(ExternalSystem()), uid, run_id)
    key = {**headers, "Idempotency-Key": "resolve-op-key-race1"}
    responses = await asyncio.gather(*(
        client.post(f"/api/v1/tool-operations/{op}/resolve", json={"outcome": "confirmed_applied"}, headers=key)
        for _ in range(5)))
    assert [r.status_code for r in responses] == [200] * 5
    assert len(await _decisions(session, op)) == 1 and len(await _audits(session, op)) == 1


async def test_concurrent_conflicting_resolutions_exactly_one_wins(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers, uid, run_id = await _owner(client, session, "unc_race")
    op = await _uncertain_op(FakeTool(ExternalSystem()), uid, run_id)
    outcomes = ["confirmed_applied", "confirmed_not_applied"] * 3
    responses = await asyncio.gather(*(
        client.post(f"/api/v1/tool-operations/{op}/resolve", json={"outcome": o}, headers=headers)
        for o in outcomes))
    codes = sorted(r.status_code for r in responses)
    assert codes == [200] + [409] * 5, [r.text for r in responses]
    winner = next(r.json() for r in responses if r.status_code == 200)
    decisions = await _decisions(session, op)
    assert len(decisions) == 1 and decisions[0].outcome == winner["decisions"][0]["outcome"]
    assert len(await _audits(session, op)) == 1


async def test_service_level_race_on_separate_connections(independent_session_client, independent_session):
    """Two decisions on separate connections, both past the read: the
    compare-and-set lets exactly one settle."""
    client, session = independent_session_client, independent_session
    _headers, uid, run_id = await _owner(client, session, "unc_race_svc")
    op = await _uncertain_op(FakeTool(ExternalSystem()), uid, run_id)
    factory = get_session_factory()

    async def decide(outcome):
        async with factory() as s:
            try:
                await ToolOperationService(s).resolve(op, uid, outcome)
                await s.commit()
                return "ok"
            except ConflictError:
                await s.rollback()
                return "conflict"

    results = await asyncio.gather(decide("confirmed_applied"), decide("confirmed_not_applied"),
                                   decide("confirmed_applied"))
    assert sorted(results) == ["conflict", "conflict", "ok"]


async def test_database_refuses_a_second_final_decision_for_an_episode(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    _headers, uid, run_id = await _owner(client, session, "unc_db_guard")
    op = await _uncertain_op(FakeTool(ExternalSystem()), uid, run_id)
    common = dict(operation_id=op, user_id=uid, actor="owner", verified=False, episode=1, evidence={})
    session.add(ToolOperationDecision(outcome="applied", **common))
    await session.commit()
    session.add(ToolOperationDecision(outcome="not_applied", **common))
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()
    session.add(ToolOperationDecision(outcome="unresolved", **common))
    await session.commit()  # non-final notes are allowed
    # An owner assertion can never be stored as verified.
    session.add(ToolOperationDecision(**{**common, "verified": True}, outcome="unresolved"))
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()


# --- reconciliation -----------------------------------------------------------------------


async def test_owner_reconcile_verifies_applied_and_not_applied(independent_session_client, independent_session,
                                                                monkeypatch):
    client, session = independent_session_client, independent_session
    headers, uid, run_id = await _owner(client, session, "unc_verify")
    world = ExternalSystem()
    tool = FakeTool(world, reconcilable=True)
    _use_tool(monkeypatch, tool)
    applied = await _uncertain_op(tool, uid, run_id, "a", reconcilable_effect=True)
    # "b": the reference was recorded but the effect is not in the external system.
    tool.fail_next = [ToolOutcomeUncertain("lost")]
    out = await _executor(tool, uid, run_id).execute("fake_post", {"item": "b"})
    not_applied = _op_id(out)
    await session.execute(text("UPDATE tool_operations SET reference = '{\"ref\": \"r-missing\"}' WHERE id = :i"),
                          {"i": not_applied})
    await session.commit()

    listed = (await client.get("/api/v1/tool-operations?status=uncertain", headers=headers)).json()
    assert all(o["reconcilable"] for o in listed)
    calls = tool.calls

    r = await client.post(f"/api/v1/tool-operations/{applied}/reconcile", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "completed" and body["resolution"] == "reconciled"
    assert body["resolution_kind"] == "verified"
    (d,) = body["decisions"]
    assert d["actor"] == "reconciliation" and d["verified"] is True and d["outcome"] == "applied"
    assert d["evidence"]["trigger"] == "owner" and d["evidence"]["reference"] == {"ref": "r1"}
    assert "reconciled" in d["evidence"]["result_excerpt"]

    r = await client.post(f"/api/v1/tool-operations/{not_applied}/reconcile", headers=headers)
    body = r.json()
    assert body["status"] == "failed" and body["resolution"] == "reconciled_not_executed"
    assert body["decisions"][0]["outcome"] == "not_applied" and body["decisions"][0]["verified"] is True
    assert tool.calls == calls  # verification never re-executes the call

    audits = await _audits(session, applied)
    assert [(a.action, a.details["verified"]) for a in audits] == [("tool_operation.reconciled", True)]


async def test_reconcile_that_cannot_tell_keeps_the_operation_uncertain(independent_session_client,
                                                                       independent_session, monkeypatch):
    client, session = independent_session_client, independent_session
    headers, uid, run_id = await _owner(client, session, "unc_unknown")
    tool = FakeTool(ExternalSystem(), reconcilable=True)
    _use_tool(monkeypatch, tool)
    op = await _uncertain_op(tool, uid, run_id)  # failed before the effect: no reference recorded

    r = await client.post(f"/api/v1/tool-operations/{op}/reconcile", headers=headers)
    body = r.json()
    assert r.status_code == 200 and body["status"] == "uncertain" and body["resolution_kind"] is None
    (d,) = body["decisions"]
    assert (d["actor"], d["outcome"], d["verified"]) == ("reconciliation", "unresolved", False)
    assert "could not establish" in d["evidence"]["reason"]

    # A tool with no reconciliation path: also unresolved, with the reason.
    plain = PlainTool(ExternalSystem(), tool_id="fake_plain")
    _use_tool(monkeypatch, plain)
    op2 = await _uncertain_op(plain, uid, run_id)
    assert (await client.get(f"/api/v1/tool-operations/{op2}", headers=headers)).json()["reconcilable"] is False
    body = (await client.post(f"/api/v1/tool-operations/{op2}/reconcile", headers=headers)).json()
    assert body["status"] == "uncertain" and "no way to check" in body["decisions"][0]["evidence"]["reason"]

    # A hanging external system is bounded and stays unknown.
    async def hang(*_a, **_k):
        await asyncio.sleep(30)

    tool.reconcile = hang
    _use_tool(monkeypatch, tool)
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "tool_operation_reconcile_timeout_seconds", 0.2)
    body = (await client.post(f"/api/v1/tool-operations/{op}/reconcile", headers=headers)).json()
    assert body["status"] == "uncertain" and "did not answer" in body["decisions"][-1]["evidence"]["reason"]


async def test_automatic_reconciliation_is_recorded_as_verified(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers, uid, run_id = await _owner(client, session, "unc_auto")
    tool = FakeTool(ExternalSystem(), reconcilable=True)
    op = await _uncertain_op(tool, uid, run_id, reconcilable_effect=True)
    out = await _executor(tool, uid, run_id, attempt=1).execute("fake_post", {"item": "a"})
    # Reconciled, then replayed from the verified result: not re-executed.
    assert out.success and out.replayed and "reconciled" in out.output and tool.calls == 1
    body = (await client.get(f"/api/v1/tool-operations/{op}", headers=headers)).json()
    assert body["resolution_kind"] == "verified"
    (d,) = body["decisions"]
    assert d["verified"] and d["evidence"]["trigger"] == "automatic"


async def test_original_arguments_are_sealed_and_preserved(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    _headers, uid, run_id = await _owner(client, session, "unc_sealed")
    op = await _uncertain_op(FakeTool(ExternalSystem()), uid, run_id, "secret-ish value")
    row = (await session.execute(select(ToolOperation).where(ToolOperation.id == op))).scalar_one()
    session.expunge_all()
    await session.rollback()
    assert "secret-ish value" not in row.arguments_sealed
    args, ctx = idempotency.unseal_arguments(row.arguments_sealed)
    assert args == {"item": "secret-ish value"} and set(ctx) >= {"project_id", "browser_scope"}


# --- notifications --------------------------------------------------------------------


async def test_owner_is_notified_once_per_episode(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers, uid, run_id = await _owner(client, session, "unc_notify")
    tool = FakeTool(ExternalSystem())
    op = await _uncertain_op(tool, uid, run_id)
    # Duplicate events: re-dispatches and concurrent announcements.
    for attempt in (1, 2):
        await _executor(tool, uid, run_id, attempt=attempt).execute("fake_post", {"item": "a"})
    await asyncio.gather(*(idempotency.announce_uncertain(op) for _ in range(6)))
    notes = await _notifications(session, uid)
    assert [(n.kind, n.resource_type, n.resource_id) for n in notes] == [("tool_operation.uncertain", "tool_operation", op)]

    # A new episode (owner said "not applied", the re-run was lost again) notifies again, once.
    await client.post(f"/api/v1/tool-operations/{op}/resolve", json={"outcome": "confirmed_not_applied"}, headers=headers)
    tool.fail_next = [ToolOutcomeUncertain("lost again")]
    await _executor(tool, uid, run_id, attempt=3).execute("fake_post", {"item": "a"})
    await idempotency.announce_uncertain(op)
    assert len(await _notifications(session, uid)) == 2


async def test_notification_respects_preferences(independent_session_client, independent_session, monkeypatch):
    client, session = independent_session_client, independent_session
    headers, uid, run_id = await _owner(client, session, "unc_prefs")
    r = await client.put("/api/v1/proactive/notification-preferences", json={"muted_kinds": ["tool_operation.uncertain"]},
                         headers=headers)
    assert r.status_code == 200, r.text
    await _uncertain_op(FakeTool(ExternalSystem()), uid, run_id)
    assert await _notifications(session, uid) == []

    # Quiet hours (pinned to "now", so the test does not depend on the clock):
    # a warning is held, not delivered.
    from app.proactive import logic
    monkeypatch.setattr(logic, "in_quiet_hours", lambda *a, **k: True)
    r = await client.put("/api/v1/proactive/notification-preferences", json={
        "muted_kinds": [], "quiet_enabled": True,
    }, headers=headers)
    assert r.status_code == 200, r.text
    await _uncertain_op(FakeTool(ExternalSystem(), tool_id="fake_other"), uid, run_id, "b")
    assert await _notifications(session, uid) == []
    held = (await session.execute(text("SELECT kind FROM held_notifications WHERE user_id = :u"), {"u": uid})).all()
    await session.rollback()
    assert [h.kind for h in held] == ["tool_operation.uncertain"]

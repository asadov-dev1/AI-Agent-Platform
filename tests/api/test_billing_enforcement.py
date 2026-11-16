"""Phase 14: plan limits, metering, seats and feature gates -- integrated
with the existing quota / API-key / organization systems."""
import pytest
from sqlalchemy import select, update

from app.domain.billing.models import Plan, UsageMeterEvent
from app.services.usage_meter_service import UsageMeterService
from tests.billing_helpers import BILL, billing_test_mode, complete  # noqa: F401
from tests.org_helpers import relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import fake_analyzer, make_admin, register_and_login, user_id_of

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")
ORG = "/api/v1/organizations"


async def _set_limits(db_session, key, limits=None, features=None):
    values = {}
    if limits is not None:
        values["limits"] = limits
    if features is not None:
        values["features"] = features
    await db_session.execute(update(Plan).where(Plan.key == key).values(**values))
    await db_session.commit()


async def _subscribe_pro(client, headers):
    created = await client.post(f"{BILL}/checkout", json={"plan_key": "pro", "interval": "month"}, headers=headers)
    assert created.status_code == 201, created.text
    await complete(client, headers, created.json()["url"])


async def test_plan_limit_applies_and_admin_override_wins(client, db_session, billing_test_mode, monkeypatch):
    admin = await register_and_login(client, "enf_admin")
    await make_admin(db_session, await user_id_of(client, admin))
    headers = await register_and_login(client, "enf_user")
    uid = await user_id_of(client, headers)
    await _set_limits(db_session, "pro", {"daily_messages": 1, "monthly_tokens": 0})
    # Free: untouched (inherits platform default = unlimited).
    assert (await client.get("/api/v1/usage/quota", headers=headers)).json()["daily_message_limit"] == 0
    await _subscribe_pro(client, headers)
    quota = (await client.get("/api/v1/usage/quota", headers=headers)).json()
    assert quota["daily_message_limit"] == 1  # plan limit now applies

    fake_analyzer(monkeypatch)
    conversation = (await client.post("/api/v1/conversations", json={}, headers=headers)).json()["id"]
    first = await client.post(f"/api/v1/conversations/{conversation}/messages", json={"content": "hi"}, headers=headers)
    assert first.status_code == 202
    second = await client.post(f"/api/v1/conversations/{conversation}/messages", json={"content": "again"}, headers=headers)
    assert second.status_code == 429 and second.json()["error"] == "quota_exceeded"

    # An explicit admin override outranks the plan.
    put = await client.put(f"/api/v1/admin/users/{uid}/quota", json={"daily_message_limit": 5}, headers=admin)
    assert put.status_code == 200
    third = await client.post(f"/api/v1/conversations/{conversation}/messages", json={"content": "third"}, headers=headers)
    assert third.status_code == 202


async def test_cancelled_subscription_returns_to_free_behaviour(client, db_session, billing_test_mode):
    headers = await register_and_login(client, "enf_cancel")
    await _set_limits(db_session, "pro", {"daily_messages": 1})
    await _subscribe_pro(client, headers)
    assert (await client.get("/api/v1/usage/quota", headers=headers)).json()["daily_message_limit"] == 1
    await client.post(f"{BILL}/subscription/cancel", json={"immediately": True}, headers=headers)
    quota = (await client.get("/api/v1/usage/quota", headers=headers)).json()
    assert quota["daily_message_limit"] == 0


async def test_meter_ledger_is_idempotent(client, db_session):
    headers = await register_and_login(client, "meter_u")
    user = type("U", (), {"id": await user_id_of(client, headers)})
    meter = UsageMeterService(db_session)
    assert await meter.record("sandbox_seconds", 12, idempotency_key="sbx:1", user_id=user.id) is True
    assert await meter.record("sandbox_seconds", 12, idempotency_key="sbx:1", user_id=user.id) is False  # retry: no-op
    await meter.record("api_requests", 1, idempotency_key="api:9:2026", user_id=user.id, accumulate=True)
    await meter.record("api_requests", 1, idempotency_key="api:9:2026", user_id=user.id, accumulate=True)
    rows = {r.meter: r for r in (await db_session.execute(select(UsageMeterEvent))).scalars()}
    assert float(rows["sandbox_seconds"].quantity) == 12 and float(rows["api_requests"].quantity) == 2
    with pytest.raises(ValueError):
        await meter.record("api_requests", -1, idempotency_key="neg", user_id=user.id)


async def test_api_requests_are_metered_server_side_and_plan_limited(client, db_session, billing_test_mode):
    headers = await register_and_login(client, "enf_api")
    await _set_limits(db_session, "pro", {"monthly_api_requests": 3})
    await _subscribe_pro(client, headers)
    key = (await client.post("/api/v1/developer/keys", json={"name": "k", "scopes": ["usage:read", "conversations:read"]},
                             headers=headers)).json()["key"]
    auth = {"Authorization": f"Bearer {key}"}
    codes = [(await client.get("/api/v1/usage/quota", headers=auth)).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    usage = {l["meter"]: l for l in (await client.get(f"{BILL}/usage", headers=headers)).json()}
    assert float(usage["api_requests"]["used"]) == 3 and float(usage["api_requests"]["limit"]) == 3
    assert usage["api_requests"]["exceeded"] is True


async def test_free_user_api_use_is_not_limited(client, db_session):
    headers = await register_and_login(client, "enf_free_api")
    key = (await client.post("/api/v1/developer/keys", json={"name": "k", "scopes": ["usage:read"]}, headers=headers)).json()["key"]
    auth = {"Authorization": f"Bearer {key}"}
    codes = [(await client.get("/api/v1/usage/quota", headers=auth)).status_code for _ in range(5)]
    assert codes == [200] * 5


async def test_storage_limit_blocks_upload(client, db_session, billing_test_mode):
    from tests.platform_helpers import create_project

    headers = await register_and_login(client, "enf_store")
    await _set_limits(db_session, "pro", {"storage_bytes": 100})
    await _subscribe_pro(client, headers)
    project = await create_project(client, headers, "store")
    big = await client.post(f"/api/v1/projects/{project}/files", files={"file": ("big.txt", b"x" * 500, "text/plain")}, headers=headers)
    assert big.status_code == 429 and big.json()["error"] == "quota_exceeded"
    ok = await client.post(f"/api/v1/projects/{project}/files", files={"file": ("ok.txt", b"x" * 50, "text/plain")}, headers=headers)
    assert ok.status_code == 201, ok.text


async def _team_org(client, db_session, owner, seats):
    org = (await client.post(ORG, json={"name": "Seat Co"}, headers=owner)).json()
    admin = await register_and_login(client, "enf_platform_admin")
    await make_admin(db_session, await user_id_of(client, admin))
    grant = await client.post("/api/v1/admin/billing/subscriptions", headers=admin, json={
        "organization_id": org["id"], "plan_key": "team", "seats": seats, "reason": "test grant"})
    assert grant.status_code == 201, grant.text
    return org, admin


async def test_seat_limit_blocks_invites_and_overview_reports_usage(client, db_session):
    owner = await register_and_login(client, "enf_owner")
    org, _ = await _team_org(client, db_session, owner, seats=2)
    await register_and_login(client, "enf_m1")
    await register_and_login(client, "enf_m2")
    ok = await client.post(f"{ORG}/{org['id']}/invitations", json={"username": "enf_m1", "role": "member"}, headers=owner)
    assert ok.status_code == 201  # owner + 1 pending = 2 seats
    full = await client.post(f"{ORG}/{org['id']}/invitations", json={"username": "enf_m2", "role": "member"}, headers=owner)
    assert full.status_code == 402 and full.json()["error"] == "payment_required"
    overview = (await client.get(f"{ORG}/{org['id']}/billing", headers=owner)).json()
    assert overview["source"] == "subscription" and overview["seats_in_use"] == 2 and overview["subscription"]["seats"] == 2


async def test_unbilled_org_has_no_seat_cap_and_feature_gates_only_bind_billed_orgs(client, db_session):
    owner = await register_and_login(client, "enf_legacy")
    org = (await client.post(ORG, json={"name": "Legacy Co"}, headers=owner)).json()
    overview = (await client.get(f"{ORG}/{org['id']}/billing", headers=owner)).json()
    assert overview["source"] == "unbilled" and overview["plan"] is None
    for name in ("l1", "l2", "l3"):
        await register_and_login(client, f"enf_{name}")
        assert (await client.post(f"{ORG}/{org['id']}/invitations", json={"username": f"enf_{name}", "role": "member"},
                                  headers=owner)).status_code == 201
    audit = await client.get(f"{ORG}/{org['id']}/audit", headers=owner)
    assert audit.status_code == 200  # unbilled: not gated

    team_owner = await register_and_login(client, "enf_team_owner")
    team_org, _ = await _team_org(client, db_session, team_owner, seats=5)
    await _set_limits(db_session, "team", features={"priority_support": True})  # no audit_export / sso
    gated = await client.get(f"{ORG}/{team_org['id']}/audit", headers=team_owner)
    assert gated.status_code == 402
    await _set_limits(db_session, "team", features={"audit_export": True})
    assert (await client.get(f"{ORG}/{team_org['id']}/audit", headers=team_owner)).status_code == 200


async def test_org_billing_is_permission_checked(client, db_session):
    owner = await register_and_login(client, "enf_perm_owner")
    org = (await client.post(ORG, json={"name": "Perm Co"}, headers=owner)).json()
    outsider = await register_and_login(client, "enf_outsider")
    assert (await client.get(f"{ORG}/{org['id']}/billing", headers=outsider)).status_code == 404
    member = await register_and_login(client, "enf_member")
    invite = (await client.post(f"{ORG}/{org['id']}/invitations", json={"username": "enf_member", "role": "member"}, headers=owner)).json()
    await client.post(f"/api/v1/organization-invitations/{invite['id']}/accept", headers=member)
    assert (await client.get(f"{ORG}/{org['id']}/billing", headers=member)).status_code == 403
    assert (await client.post(f"{ORG}/{org['id']}/billing/checkout", json={"plan_key": "team", "seats": 3}, headers=member)).status_code == 403
    # Designated billing owner may manage without a privileged role... but only an org owner can designate.
    assert (await client.put(f"{ORG}/{org['id']}/billing/owner", json={"user_id": 1}, headers=member)).status_code == 403


async def _org_project(client, owner, org_id):
    ws = await client.post(f"{ORG}/{org_id}/workspaces", json={"name": "Shared", "visibility": "private"}, headers=owner)
    assert ws.status_code == 201, ws.text
    project = await client.post(f"{ORG}/{org_id}/workspaces/{ws.json()['id']}/projects", json={"name": "P"}, headers=owner)
    assert project.status_code == 201, project.text
    return project.json()["id"]


async def test_org_storage_hard_limit_enforced(client, db_session):
    owner = await register_and_login(client, "orgq_storage")
    org, _ = await _team_org(client, db_session, owner, seats=3)
    project = await _org_project(client, owner, org["id"])
    await _set_limits(db_session, "team", {"storage_bytes": 100})
    up = lambda n: client.post(f"/api/v1/projects/{project}/files", files={"file": ("a.txt", b"x" * n, "text/plain")}, headers=owner)
    assert (await up(60)).status_code == 201
    blocked = await up(60)  # 60 + 60 > 100
    assert blocked.status_code == 429 and blocked.json()["error"] == "quota_exceeded"
    assert "organization" in blocked.json()["message"].lower()


async def test_unbilled_org_is_not_restricted(client, db_session):
    owner = await register_and_login(client, "orgq_unbilled")
    org = (await client.post(ORG, json={"name": "Free Co"}, headers=owner)).json()
    project = await _org_project(client, owner, org["id"])
    await _set_limits(db_session, "team", {"storage_bytes": 1})
    ok = await client.post(f"/api/v1/projects/{project}/files", files={"file": ("a.txt", b"x" * 500, "text/plain")}, headers=owner)
    assert ok.status_code == 201


async def test_org_api_and_sandbox_limits_use_org_meters(client, db_session):
    owner = await register_and_login(client, "orgq_api")
    org, _ = await _team_org(client, db_session, owner, seats=3)
    await _set_limits(db_session, "team", {"monthly_api_requests": 2, "monthly_sandbox_seconds": 5})
    key = (await client.post("/api/v1/developer/keys", json={"name": "k", "scopes": ["usage:read"]}, headers=owner)).json()["key"]
    auth = {"Authorization": f"Bearer {key}"}
    codes = [(await client.get("/api/v1/usage/quota", headers=auth)).status_code for _ in range(3)]
    assert codes == [200, 200, 429]

    meter = UsageMeterService(db_session)
    from app.core.exceptions import QuotaExceededError
    from app.domain.sandbox.models import Sandbox  # noqa: F401
    await meter.ensure_org_available(org["id"], "sandbox_seconds")  # nothing used yet
    used = await meter._org_used(org["id"], "api_requests")
    assert used == 2
    with pytest.raises(QuotaExceededError) as exc:
        await meter.ensure_org_available(org["id"], "api_requests")
    assert exc.value.limit == "org_monthly_api_requests" if hasattr(exc.value, "limit") else True

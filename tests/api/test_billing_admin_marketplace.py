"""Phase 14: plan changes, admin controls (config, grant, refund, events,
audit history) and the paid-marketplace foundation (purchase -> install,
revenue attribution, refund reversal; no payouts)."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from app.domain.billing.models import BillingEvent, Subscription
from app.services.billing_state_service import BillingStateService
from tests.api.test_marketplace_ecosystem import _install, _listing, _people, _publish
from tests.billing_helpers import BILL, billing_test_mode, complete  # noqa: F401
from tests.org_helpers import relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import make_admin, register_and_login, user_id_of

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")
ORG = "/api/v1/organizations"
ADMIN = "/api/v1/admin/billing"


async def _admin(client, db_session, name="bill_admin"):
    headers = await register_and_login(client, name)
    await make_admin(db_session, await user_id_of(client, headers))
    return headers


async def _team(client, owner, seats=3, interval="month"):
    org = (await client.post(ORG, json={"name": "Team Co"}, headers=owner)).json()
    created = await client.post(f"{ORG}/{org['id']}/billing/checkout",
                                json={"plan_key": "team", "interval": interval, "seats": seats}, headers=owner)
    assert created.status_code == 201, created.text
    session_id = created.json()["url"].split("session=")[1]
    done = await client.post(f"{BILL}/test/complete", json={"session_id": session_id}, headers=owner)
    assert done.status_code == 200, done.text
    return org


async def test_org_subscription_upgrade_is_immediate_and_downgrade_is_scheduled(client, db_session, billing_test_mode):
    owner = await register_and_login(client, "chg_owner")
    org = await _team(client, owner, seats=3)
    base = f"{ORG}/{org['id']}/billing"
    overview = (await client.get(base, headers=owner)).json()
    assert overview["subscription"]["seats"] == 3 and overview["plan"]["key"] == "team"

    up = (await client.post(f"{base}/subscription/change", json={"plan_key": "team", "interval": "month", "seats": 6}, headers=owner)).json()
    assert up["subscription"]["seats"] == 6 and up["subscription"]["pending_seats"] is None  # applied now

    down = (await client.post(f"{base}/subscription/change", json={"plan_key": "team", "interval": "month", "seats": 4}, headers=owner)).json()
    assert down["subscription"]["seats"] == 6          # keeps what was paid for until the period ends
    assert down["subscription"]["pending_seats"] == 4

    # Below current usage is refused (owner = 1 seat; min plan seats = 2).
    low = await client.post(f"{base}/subscription/change", json={"plan_key": "team", "interval": "month", "seats": 1}, headers=owner)
    assert low.status_code == 422
    same = await client.post(f"{base}/subscription/change", json={"plan_key": "team", "interval": "month", "seats": 6}, headers=owner)
    assert same.status_code == 200  # choosing the current plan cancels the scheduled downgrade
    assert same.json()["subscription"]["pending_seats"] is None

    await client.post(f"{base}/subscription/change", json={"plan_key": "team", "interval": "year", "seats": 6}, headers=owner)
    sub = (await db_session.execute(select(Subscription))).scalar_one()
    assert sub.pending_interval == "year"
    # Period ends -> the maintenance path applies it locally.
    sub.current_period_end = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db_session.commit()
    assert await BillingStateService(db_session).apply_due_pending_changes() == 1
    await db_session.commit()
    after = (await client.get(base, headers=owner)).json()["subscription"]
    assert after["interval"] == "year" and after["pending_plan_key"] is None


async def test_individual_cannot_buy_org_plan_and_enterprise_is_not_self_serve(client, billing_test_mode):
    headers = await register_and_login(client, "chg_scope")
    wrong = await client.post(f"{BILL}/checkout", json={"plan_key": "team", "interval": "month"}, headers=headers)
    assert wrong.status_code == 422
    ent = await client.post(f"{BILL}/checkout", json={"plan_key": "enterprise", "interval": "month"}, headers=headers)
    assert ent.status_code == 422
    free = await client.post(f"{BILL}/checkout", json={"plan_key": "free", "interval": "month"}, headers=headers)
    assert free.status_code == 422


async def test_admin_plan_configuration_validated_audited_and_permissioned(client, db_session):
    admin = await _admin(client, db_session)
    user = await register_and_login(client, "plan_user")
    plans = (await client.get(f"{ADMIN}/plans", headers=admin)).json()
    pro = next(p for p in plans if p["key"] == "pro")
    assert (await client.patch(f"{ADMIN}/plans/{pro['id']}", json={"price_cents_month": 1}, headers=user)).status_code == 403
    assert (await client.get(f"{ADMIN}/plans", headers=user)).status_code == 403
    bad = await client.patch(f"{ADMIN}/plans/{pro['id']}", json={"limits": {"made_up": 1}}, headers=admin)
    assert bad.status_code == 422
    assert (await client.patch(f"{ADMIN}/plans/{pro['id']}", json={"limits": {"daily_messages": -1}}, headers=admin)).status_code == 422
    assert (await client.patch(f"{ADMIN}/plans/{pro['id']}", json={"features": {"sso": "yes"}}, headers=admin)).status_code == 422
    ok = await client.patch(f"{ADMIN}/plans/{pro['id']}", json={"price_cents_month": 2500, "limits": {"daily_messages": 777}}, headers=admin)
    assert ok.status_code == 200 and ok.json()["price_cents_month"] == 2500 and ok.json()["limits"] == {"daily_messages": 777}
    free = next(p for p in plans if p["key"] == "free")
    assert (await client.patch(f"{ADMIN}/plans/{free['id']}", json={"is_active": False}, headers=admin)).status_code == 422
    audit = (await client.get(f"{ADMIN}/audit", headers=admin)).json()
    assert [e["action"] for e in audit] == ["billing.plan_updated"]
    assert audit[0]["details"]["before"]["price_cents_month"] == 2000 and audit[0]["actor_user_id"]


async def test_admin_grant_manual_subscription_and_cancel(client, db_session):
    admin = await _admin(client, db_session)
    user = await register_and_login(client, "grant_user")
    uid = await user_id_of(client, user)
    body = {"user_id": uid, "plan_key": "pro", "reason": "contract A"}
    assert (await client.post(f"{ADMIN}/subscriptions", json=body, headers=user)).status_code == 403
    assert (await client.post(f"{ADMIN}/subscriptions", json={**body, "organization_id": 1}, headers=admin)).status_code == 422
    assert (await client.post(f"{ADMIN}/subscriptions", json={**body, "plan_key": "team"}, headers=admin)).status_code == 422
    assert (await client.post(f"{ADMIN}/subscriptions", json=body, headers=admin)).status_code == 201
    assert (await client.post(f"{ADMIN}/subscriptions", json=body, headers=admin)).status_code == 409
    overview = (await client.get(f"{BILL}/overview", headers=user)).json()
    assert overview["source"] == "subscription" and overview["subscription"]["provider"] == "manual"
    # A manual (invoiced) subscription is not self-service changeable.
    assert (await client.post(f"{BILL}/subscription/cancel", json={}, headers=user)).status_code in (409, 503)
    account_id = (await client.get(f"{ADMIN}/accounts", headers=admin)).json()[0]["id"]
    canceled = await client.post(f"{ADMIN}/accounts/{account_id}/cancel", json={"reason": "contract ended", "immediately": True}, headers=admin)
    assert canceled.status_code == 200 and canceled.json()["status"] == "canceled"
    assert (await client.get(f"{BILL}/overview", headers=user)).json()["source"] == "free"
    actions = [e["action"] for e in (await client.get(f"{ADMIN}/audit", headers=admin)).json()]
    assert "billing.subscription_granted" in actions and "billing.admin_canceled" in actions


async def test_manual_subscription_expires_at_period_end(client, db_session):
    admin = await _admin(client, db_session)
    user = await register_and_login(client, "expiry_user")
    uid = await user_id_of(client, user)
    end = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    assert (await client.post(f"{ADMIN}/subscriptions", json={"user_id": uid, "plan_key": "pro", "reason": "trial comp", "period_end": end}, headers=admin)).status_code == 201
    assert (await client.get(f"{BILL}/overview", headers=user)).json()["source"] == "subscription"
    await db_session.execute(update(Subscription).values(current_period_end=datetime.now(timezone.utc) - timedelta(days=1)))
    await db_session.commit()
    assert (await client.get(f"{BILL}/overview", headers=user)).json()["source"] == "free"


async def test_refund_partial_full_idempotent_and_bounded(client, db_session, billing_test_mode):
    admin = await _admin(client, db_session)
    user = await register_and_login(client, "refund_user")
    created = (await client.post(f"{BILL}/checkout", json={"plan_key": "pro", "interval": "month"}, headers=user)).json()
    await complete(client, user, created["url"])
    payment = (await client.get(f"{BILL}/payments", headers=user)).json()[0]
    url = f"{ADMIN}/payments/{payment['id']}/refund"
    assert (await client.post(url, json={"reason": "goodwill", "amount_cents": 500}, headers=admin)).status_code == 422  # no key
    assert (await client.post(url, json={"reason": "goodwill", "amount_cents": 500}, headers={**admin, "Idempotency-Key": "k-12345678"})).status_code == 201
    replay = await client.post(url, json={"reason": "goodwill", "amount_cents": 500}, headers={**admin, "Idempotency-Key": "k-12345678"})
    assert replay.status_code == 201
    refunded = (await client.get(f"{BILL}/payments", headers=user)).json()[0]
    assert refunded["amount_refunded_cents"] == 500 and refunded["status"] == "partially_refunded"  # replay did not refund twice
    over = await client.post(url, json={"reason": "too much", "amount_cents": 1600}, headers={**admin, "Idempotency-Key": "k-87654321"})
    assert over.status_code == 422
    rest = await client.post(url, json={"reason": "remainder"}, headers={**admin, "Idempotency-Key": "k-11223344"})
    assert rest.status_code == 201 and rest.json()["amount_cents"] == 1500
    final = (await client.get(f"{BILL}/payments", headers=user)).json()[0]
    assert final["status"] == "refunded" and final["amount_refunded_cents"] == 2000
    assert (await client.post(url, json={"reason": "again"}, headers={**admin, "Idempotency-Key": "k-99999999"})).status_code == 422
    assert (await client.post(url, json={"reason": "x", "amount_cents": 1}, headers={**user, "Idempotency-Key": "k-00000000"})).status_code == 403
    acct = (await client.get(f"{ADMIN}/accounts", headers=admin)).json()[0]["id"]
    adj = (await client.get(f"{ADMIN}/accounts/{acct}/adjustments", headers=admin)).json()
    assert sorted(a["amount_cents"] for a in adj) == [500, 1500] and all(a["status"] == "completed" for a in adj)


async def test_admin_manual_credit_and_adjustment_entries_are_idempotent_and_audited(client, db_session, billing_test_mode):
    admin = await _admin(client, db_session, name="adj_admin")
    admin_id = await user_id_of(client, admin)
    user = await register_and_login(client, "adj_user")
    created = (await client.post(f"{BILL}/checkout", json={"plan_key": "pro", "interval": "month"}, headers=user)).json()
    await complete(client, user, created["url"])
    acct = (await client.get(f"{ADMIN}/accounts", headers=admin)).json()[0]["id"]
    url = f"{ADMIN}/accounts/{acct}/adjustments"
    credit = {"kind": "credit", "amount_cents": 1250, "reason": "  service credit  "}

    # Permission, account existence, body and Idempotency-Key validation.
    assert (await client.post(url, json=credit, headers={**user, "Idempotency-Key": "adj-key-0001"})).status_code == 403
    assert (await client.post(url, json=credit, headers=admin)).status_code == 422
    assert (await client.post(url, json=credit, headers={**admin, "Idempotency-Key": "short"})).status_code == 422
    bad_url = f"{ADMIN}/accounts/99999999/adjustments"
    assert (await client.post(bad_url, json=credit, headers={**admin, "Idempotency-Key": "adj-key-0002"})).status_code == 404
    for invalid in (
        {**credit, "kind": "refund"},
        {**credit, "amount_cents": 0},
        {**credit, "reason": "  ab  "},
    ):
        assert (await client.post(url, json=invalid, headers={**admin, "Idempotency-Key": "adj-key-0003"})).status_code == 422

    # Create a credit; whitespace is stripped, the row is completed and attributed.
    headers = {**admin, "Idempotency-Key": "adj-key-0004"}
    made = await client.post(url, json=credit, headers=headers)
    assert made.status_code == 201, made.text
    row = made.json()
    assert row["kind"] == "credit" and row["amount_cents"] == 1250 and row["currency"] == "USD"
    assert row["reason"] == "service credit" and row["status"] == "completed"
    assert row["payment_id"] is None and row["actor_user_id"] == admin_id

    # An identical retry returns the same row; the same key with different
    # parameters is refused rather than silently returning the old entry.
    replay = await client.post(url, json=credit, headers=headers)
    assert replay.status_code == 201 and replay.json()["id"] == row["id"]
    conflict = await client.post(url, json={**credit, "amount_cents": 999}, headers=headers)
    assert conflict.status_code == 409

    # A manual adjustment (no payment) is also a completed ledger entry.
    adj = await client.post(
        url, json={"kind": "adjustment", "amount_cents": 300, "reason": "rounding"},
        headers={**admin, "Idempotency-Key": "adj-key-0005"},
    )
    assert adj.status_code == 201 and adj.json()["kind"] == "adjustment" and adj.json()["amount_cents"] == 300

    ledger = (await client.get(url, headers=admin)).json()
    assert [(a["kind"], a["amount_cents"], a["status"]) for a in ledger[:2]] == [
        ("adjustment", 300, "completed"), ("credit", 1250, "completed"),
    ]

    actions = {e["action"]: e for e in (await client.get(f"{ADMIN}/audit", headers=admin)).json()}
    assert actions["billing.credit_recorded"]["resource_id"] == str(row["id"])
    assert actions["billing.credit_recorded"]["actor_user_id"] == admin_id
    assert actions["billing.adjustment_recorded"]["details"]["amount_cents"] == 300


async def test_provider_refund_failure_is_recorded_not_applied(client, db_session, billing_test_mode, monkeypatch):
    from app.billing.base import PaymentProviderError
    from app.billing.test_provider import TestProvider

    admin = await _admin(client, db_session)
    user = await register_and_login(client, "refund_fail")
    await complete(client, user, (await client.post(f"{BILL}/checkout", json={"plan_key": "pro", "interval": "month"}, headers=user)).json()["url"])
    payment = (await client.get(f"{BILL}/payments", headers=user)).json()[0]

    async def boom(self, **kw):
        raise PaymentProviderError("provider down")

    monkeypatch.setattr(TestProvider, "refund_payment", boom)
    failed = await client.post(f"{ADMIN}/payments/{payment['id']}/refund", json={"reason": "try"}, headers={**admin, "Idempotency-Key": "k-fail-0001"})
    assert failed.status_code == 502
    assert (await client.get(f"{BILL}/payments", headers=user)).json()[0]["amount_refunded_cents"] == 0
    acct = (await client.get(f"{ADMIN}/accounts", headers=admin)).json()[0]["id"]
    assert [a["status"] for a in (await client.get(f"{ADMIN}/accounts/{acct}/adjustments", headers=admin)).json()] == ["failed"]


async def test_admin_events_list_and_requeue(client, db_session, billing_test_mode):
    admin = await _admin(client, db_session)
    user = await register_and_login(client, "events_user")
    await complete(client, user, (await client.post(f"{BILL}/checkout", json={"plan_key": "pro", "interval": "month"}, headers=user)).json()["url"])
    events = (await client.get(f"{ADMIN}/events?status=processed", headers=admin)).json()
    assert {e["event_type"] for e in events} >= {"customer.subscription.created", "invoice.paid", "checkout.session.completed"}
    assert all("payload" not in e for e in events)
    assert (await client.get(f"{ADMIN}/events", headers=user)).status_code == 403
    first = events[0]
    requeued = await client.post(f"{ADMIN}/events/{first['id']}/requeue", headers=admin)
    assert requeued.status_code == 200 and requeued.json()["status"] == "failed" and requeued.json()["attempts"] == 0
    assert (await client.post(f"{ADMIN}/events/99999999/requeue", headers=admin)).status_code == 404


async def test_billing_is_closed_to_api_keys(client, billing_test_mode):
    headers = await register_and_login(client, "key_billing")
    key = (await client.post("/api/v1/developer/keys", json={"name": "k", "scopes": ["usage:read", "usage:write"][:1]}, headers=headers)).json()["key"]
    auth = {"Authorization": f"Bearer {key}"}
    assert (await client.get(f"{BILL}/overview", headers=auth)).status_code == 403
    assert (await client.post(f"{BILL}/checkout", json={"plan_key": "pro"}, headers=auth)).status_code == 403


# ----- marketplace ---------------------------------------------------------------

async def _paid_listing(client, db_session, price=900):
    pub, other, buyer, admin = await _people(client, db_session)
    lid = (await _listing(client, pub, slug="paid-one", pricing_model="paid", price_cents=price))["id"]
    await _publish(client, pub, admin, lid)
    return pub, buyer, admin, lid


async def test_paid_listing_purchase_unlocks_install_and_attributes_revenue(client, db_session, billing_test_mode):
    pub, buyer, admin, lid = await _paid_listing(client, db_session)
    await _install(client, buyer, lid, expect=402)                     # not purchased
    checkout = await client.post(f"{BILL}/marketplace/{lid}/checkout", headers=buyer)
    assert checkout.status_code == 201, checkout.text
    await _install(client, buyer, lid, expect=402)                     # checkout alone unlocks nothing
    assert await complete(client, buyer, checkout.json()["url"])
    await _install(client, buyer, lid)                                 # confirmed by the verified webhook
    again = await client.post(f"{BILL}/marketplace/{lid}/checkout", headers=buyer)
    assert again.status_code == 409                                    # already purchased
    [rev] = (await client.get(f"{BILL}/publisher/revenue", headers=pub)).json()
    assert rev == {"currency": "USD", "gross_cents": 900, "fee_cents": 270, "net_accrued_cents": 630,
                   "reversed_cents": 0, "entries": 1, "payouts_enabled": False}
    assert (await client.get(f"{BILL}/publisher/revenue", headers=buyer)).json() == []


async def test_purchase_rules_and_refund_reverses_revenue(client, db_session, billing_test_mode):
    pub, buyer, admin, lid = await _paid_listing(client, db_session)
    assert (await client.post(f"{BILL}/marketplace/{lid}/checkout", headers=pub)).status_code == 422   # own listing
    free = (await _listing(client, pub, slug="free-one"))["id"]
    assert (await client.post(f"{BILL}/marketplace/{free}/checkout", headers=buyer)).status_code in (404, 422)
    await complete(client, buyer, (await client.post(f"{BILL}/marketplace/{lid}/checkout", headers=buyer)).json()["url"])
    payment = (await client.get(f"{BILL}/payments", headers=buyer)).json()[0]
    assert payment["amount_cents"] == 900
    refund = await client.post(f"{ADMIN}/payments/{payment['id']}/refund", json={"reason": "buyer remorse"},
                               headers={**admin, "Idempotency-Key": "mp-refund-1"})
    assert refund.status_code == 201
    [rev] = (await client.get(f"{BILL}/publisher/revenue", headers=pub)).json()
    assert rev["net_accrued_cents"] == 0 and rev["reversed_cents"] == 630
    # A refunded purchase no longer unlocks new installs.
    await _install(client, buyer, lid, expect=402)


async def test_forged_purchase_confirmation_with_wrong_amount_is_rejected(client, db_session, billing_test_mode):
    from app.billing.test_provider import TestProvider
    from tests.billing_helpers import event, signed

    pub, buyer, admin, lid = await _paid_listing(client, db_session)
    checkout = (await client.post(f"{BILL}/marketplace/{lid}/checkout", headers=buyer)).json()
    sid = checkout["url"].split("session=")[1]
    from app.repositories.billing_repository import BillingRepository
    co = await BillingRepository(db_session).checkout_by_session("test", sid)
    account = await BillingRepository(db_session).account_by_id(co.account_id)
    body, hdr = signed(billing_test_mode, event("evt_cheap_1", "checkout.session.completed", {
        "id": sid, "customer": account.provider_customer_id, "mode": "payment", "payment_intent": "pi_cheap",
        "amount_total": 1, "currency": "usd", "payment_status": "paid"}))
    response = await client.post(f"{BILL}/webhooks/test", content=body, headers=hdr)
    assert response.json()["status"] == "dead"
    await _install(client, buyer, lid, expect=402)

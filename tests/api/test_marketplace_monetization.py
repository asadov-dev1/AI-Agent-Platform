"""Marketplace monetization: subscription listings, entitlements on
install/update/run, webhook idempotency, lifecycle, refunds, publisher
earnings and buyer history."""
import json

import pytest
from sqlalchemy import select

from app.domain.billing.models import MarketplaceSubscription
from app.domain.marketplace.models import Install
from app.services.agent_catalog_service import AgentCatalogService
from tests.api.test_marketplace_ecosystem import _install, _listing, _people, _publish
from tests.billing_helpers import BILL, billing_test_mode, complete, event, signed  # noqa: F401
from tests.org_helpers import relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import user_id_of

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")
ADMIN = "/api/v1/admin/billing"


async def _sub_listing(client, db_session, **extra):
    pub, other, buyer, admin = await _people(client, db_session)
    body = {"pricing_model": "subscription", "price_cents": 500, "billing_interval": "month", **extra}
    lid = (await _listing(client, pub, slug="sub-one", **body))["id"]
    await _publish(client, pub, admin, lid)
    return pub, other, buyer, admin, lid


async def _subscribe(client, buyer, lid):
    checkout = await client.post(f"{BILL}/marketplace/{lid}/checkout", headers=buyer)
    assert checkout.status_code == 201, checkout.text
    return await complete(client, buyer, checkout.json()["url"])


async def test_publisher_pricing_validation(client, db_session):
    pub, *_ = await _people(client, db_session)
    bad = [
        {"pricing_model": "subscription", "price_cents": 0},
        {"pricing_model": "paid", "price_cents": 900, "trial_days": 7},
        {"pricing_model": "subscription", "price_cents": 500, "currency": "JPY"},
        {"pricing_model": "paid", "price_cents": 10},
    ]
    for i, body in enumerate(bad):
        r = await client.post("/api/v1/publisher/listings", json={
            "kind": "agent", "slug": f"bad-{i}", "name": "Bad", "summary": "Bad pricing",
            "category": "productivity", **body}, headers=pub)
        assert r.status_code == 422, (body, r.text)
    made = await _listing(client, pub, slug="sub-ok", pricing_model="subscription", price_cents=900,
                          currency="EUR", trial_days=14)
    assert (made["pricing_model"], made["billing_interval"], made["trial_days"], made["currency"]) == \
        ("subscription", "month", 14, "EUR")
    # Moving to free clears interval/trial.
    r = await client.patch(f"/api/v1/publisher/listings/{made['id']}", json={"pricing_model": "free"}, headers=pub)
    assert r.status_code == 200, r.text
    assert (r.json()["price_cents"], r.json()["billing_interval"], r.json()["trial_days"]) == (0, None, 0)


async def test_subscription_unlocks_install_accrues_revenue_and_is_idempotent(client, db_session, billing_test_mode):
    pub, other, buyer, admin, lid = await _sub_listing(client, db_session)
    await _install(client, buyer, lid, expect=402)
    outcomes = await _subscribe(client, buyer, lid)
    assert "dead" not in outcomes and "failed" not in outcomes, outcomes
    await _install(client, buyer, lid)
    assert (await client.post(f"{BILL}/marketplace/{lid}/checkout", headers=buyer)).status_code == 409

    [sub] = (await client.get(f"{BILL}/marketplace/subscriptions", headers=buyer)).json()
    assert (sub["status"], sub["interval"], sub["amount_cents"]) == ("active", "month", 500)
    [rev] = (await client.get(f"{BILL}/publisher/revenue", headers=pub)).json()
    assert (rev["gross_cents"], rev["fee_cents"], rev["net_accrued_cents"]) == (500, 150, 350)
    [sale] = (await client.get(f"{BILL}/publisher/sales", headers=pub)).json()
    assert sale["kind"] == "subscription" and sale["status"] == "accrued"
    subs = (await client.get(f"{BILL}/publisher/subscriptions", headers=pub)).json()
    assert subs["by_listing"][0]["active"] == 1
    assert "user_id" not in subs["subscriptions"][0]
    invoices = (await client.get(f"{BILL}/marketplace/subscriptions/{sub['id']}/invoices", headers=buyer)).json()
    assert len(invoices) == 1 and invoices[0]["amount_paid_cents"] == 500
    assert (await client.get(f"{BILL}/marketplace/subscriptions/{sub['id']}/invoices", headers=other)).status_code == 404

    # Redelivering the same invoice event changes nothing (no second revenue entry).
    from app.domain.billing.models import BillingEvent
    stored = (await db_session.execute(select(BillingEvent).where(BillingEvent.event_type == "invoice.paid"))).scalars().first()
    body = json.dumps(stored.payload).encode()
    from app.billing.test_provider import TestProvider
    hdr = {"Stripe-Signature": TestProvider(billing_test_mode).sign_payload(body), "Content-Type": "application/json"}
    again = await client.post(f"{BILL}/webhooks/test", content=body, headers=hdr)
    assert again.json()["status"] == "duplicate"
    assert len((await client.get(f"{BILL}/publisher/sales", headers=pub)).json()) == 1

    commission = (await client.get(f"{ADMIN}/marketplace/commission", headers=admin)).json()
    assert commission[0]["commission_cents"] == 150
    assert (await client.get(f"{ADMIN}/marketplace/commission", headers=buyer)).status_code == 403


async def test_cancel_lifecycle_and_lapse_blocks_execution(client, db_session, billing_test_mode):
    pub, other, buyer, admin, lid = await _sub_listing(client, db_session)
    await _subscribe(client, buyer, lid)
    install = await _install(client, buyer, lid)
    buyer_id = await user_id_of(client, buyer)
    row = (await db_session.execute(select(Install).where(Install.id == install["id"]))).scalar_one()
    ref = f"custom:{row.custom_agent_id}"
    assert await AgentCatalogService(db_session).is_usable_agent_ref(ref, buyer_id)

    [sub] = (await client.get(f"{BILL}/marketplace/subscriptions", headers=buyer)).json()
    assert (await client.post(f"{BILL}/marketplace/subscriptions/{sub['id']}/cancel", json={},
                              headers=other)).status_code == 404
    r = await client.post(f"{BILL}/marketplace/subscriptions/{sub['id']}/cancel", json={}, headers=buyer)
    assert r.status_code == 200 and r.json()["cancel_at_period_end"] is True
    r = await client.post(f"{BILL}/marketplace/subscriptions/{sub['id']}/resume", headers=buyer)
    assert r.status_code == 200 and r.json()["cancel_at_period_end"] is False

    r = await client.post(f"{BILL}/marketplace/subscriptions/{sub['id']}/cancel", json={"immediately": True},
                          headers=buyer)
    assert r.status_code == 200 and r.json()["status"] == "canceled"
    db_session.expire_all()
    row = (await db_session.execute(select(Install).where(Install.id == install["id"]))).scalar_one()
    assert row.status == "disabled" and row.custom_agent_id is None
    assert not await AgentCatalogService(db_session).is_usable_agent_ref(ref, buyer_id)
    # Cannot re-enable or update without paying again.
    r = await client.patch(f"/api/v1/marketplace/installs/{install['id']}", json={"enabled": True}, headers=buyer)
    assert r.status_code == 402
    # Resubscribing works, with no second free trial.
    await _subscribe(client, buyer, lid)
    r = await client.patch(f"/api/v1/marketplace/installs/{install['id']}", json={"enabled": True}, headers=buyer)
    assert r.status_code == 200, r.text


async def test_trial_has_no_revenue_and_model_change_is_blocked_with_subscribers(client, db_session, billing_test_mode):
    pub, other, buyer, admin, lid = await _sub_listing(client, db_session, trial_days=7)
    await _subscribe(client, buyer, lid)
    [sub] = (await client.get(f"{BILL}/marketplace/subscriptions", headers=buyer)).json()
    assert sub["status"] == "trialing"
    await _install(client, buyer, lid)
    assert (await client.get(f"{BILL}/publisher/sales", headers=pub)).json() == []
    r = await client.patch(f"/api/v1/publisher/listings/{lid}", json={"pricing_model": "free"}, headers=pub)
    assert r.status_code == 409
    # Price change applies only to new subscribers.
    r = await client.patch(f"/api/v1/publisher/listings/{lid}", json={"price_cents": 1500}, headers=pub)
    assert r.status_code == 200
    row = (await db_session.execute(select(MarketplaceSubscription))).scalars().one()
    assert row.amount_cents == 500


async def test_private_listing_keeps_paid_access_but_is_not_purchasable(client, db_session, billing_test_mode):
    pub, other, buyer, admin, lid = await _sub_listing(client, db_session)
    await _subscribe(client, buyer, lid)
    install = await _install(client, buyer, lid)
    r = await client.patch(f"/api/v1/publisher/listings/{lid}", json={"visibility": "private"}, headers=pub)
    assert r.status_code == 200
    assert (await client.post(f"{BILL}/marketplace/{lid}/checkout", headers=other)).status_code == 404
    await _install(client, other, lid, expect=404)
    # The subscriber can still manage their install.
    r = await client.patch(f"/api/v1/marketplace/installs/{install['id']}", json={"enabled": False}, headers=buyer)
    assert r.status_code == 200


async def test_forged_subscription_without_our_checkout_is_rejected(client, db_session, billing_test_mode):
    pub, other, buyer, admin, lid = await _sub_listing(client, db_session)
    checkout = (await client.post(f"{BILL}/marketplace/{lid}/checkout", headers=buyer)).json()
    from app.repositories.billing_repository import BillingRepository
    co = await BillingRepository(db_session).checkout_by_session("test", checkout["url"].split("session=")[1])
    account = await BillingRepository(db_session).account_by_id(co.account_id)
    body, hdr = signed(billing_test_mode, event("evt_forged_sub", "customer.subscription.created", {
        "id": "sub_forged", "customer": account.provider_customer_id, "status": "active",
        "metadata": {"account_id": str(account.id), "marketplace_listing_id": str(lid),
                     "marketplace_checkout_id": "999999"},
        "items": {"data": [{"id": "si_x", "quantity": 1, "price": {"id": "p", "recurring": {"interval": "month"}}}]}}))
    r = await client.post(f"{BILL}/webhooks/test", content=body, headers=hdr)
    assert r.json()["status"] == "dead"
    await _install(client, buyer, lid, expect=402)


async def test_refunded_subscription_invoice_reverses_revenue(client, db_session, billing_test_mode):
    pub, other, buyer, admin, lid = await _sub_listing(client, db_session)
    await _subscribe(client, buyer, lid)
    payment = (await client.get(f"{BILL}/payments", headers=buyer)).json()[0]
    r = await client.post(f"{ADMIN}/payments/{payment['id']}/refund", json={"reason": "goodwill"},
                          headers={**admin, "Idempotency-Key": "mp-sub-refund"})
    assert r.status_code == 201, r.text
    [sale] = (await client.get(f"{BILL}/publisher/sales", headers=pub)).json()
    assert sale["status"] == "reversed"


async def test_one_time_purchase_history_and_receipt(client, db_session, billing_test_mode):
    pub, other, buyer, admin = await _people(client, db_session)
    lid = (await _listing(client, pub, slug="paid-x", pricing_model="paid", price_cents=900))["id"]
    await _publish(client, pub, admin, lid)
    checkout = (await client.post(f"{BILL}/marketplace/{lid}/checkout", headers=buyer)).json()
    await complete(client, buyer, checkout["url"])
    [p] = (await client.get(f"{BILL}/marketplace/purchases", headers=buyer)).json()
    assert p["status"] == "completed" and p["amount_cents"] == 900
    receipt = await client.get(f"{BILL}/marketplace/purchases/{p['id']}/receipt", headers=buyer)
    assert receipt.status_code == 200 and "USD 9.00" in receipt.text
    assert (await client.get(f"{BILL}/marketplace/purchases/{p['id']}/receipt", headers=other)).status_code == 404
    detail = (await client.get(f"/api/v1/marketplace/listings/{lid}", headers=buyer)).json()
    assert detail["entitled"] is True
    detail = (await client.get(f"/api/v1/marketplace/listings/{lid}", headers=other)).json()
    assert detail["entitled"] is False

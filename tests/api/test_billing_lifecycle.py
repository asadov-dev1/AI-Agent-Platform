"""Phase 14: subscription lifecycle, webhook verification/idempotency/retry."""
import json

from sqlalchemy import select

from app.domain.billing.models import BillingEvent, Invoice, Payment
from tests.billing_helpers import BILL, billing_test_mode, complete, event, signed  # noqa: F401
from tests.platform_helpers import register_and_login


async def _pro(client, headers):
    created = await client.post(f"{BILL}/checkout", json={"plan_key": "pro", "interval": "month"}, headers=headers)
    assert created.status_code == 201, created.text
    return created.json()


async def test_plans_listed_free_is_not_purchasable(client, billing_test_mode):
    headers = await register_and_login(client, "bill_plans")
    plans = {p["key"]: p for p in (await client.get(f"{BILL}/plans", headers=headers)).json()}
    assert list(plans) == ["free", "pro", "team", "enterprise"]
    assert plans["pro"]["purchasable"] is True
    assert plans["free"]["purchasable"] is False and plans["enterprise"]["purchasable"] is False
    assert plans["free"]["limits"] == {}  # Free inherits platform defaults: pre-billing behaviour


async def test_free_by_default_and_checkout_disabled_without_provider(client):
    headers = await register_and_login(client, "bill_free")
    overview = (await client.get(f"{BILL}/overview", headers=headers)).json()
    assert overview["source"] == "free" and overview["plan"]["key"] == "free" and overview["subscription"] is None
    assert overview["provider"] == "disabled"
    blocked = await client.post(f"{BILL}/checkout", json={"plan_key": "pro", "interval": "month"}, headers=headers)
    assert blocked.status_code == 503 and blocked.json()["error"] == "payments_unavailable"


async def test_checkout_confirm_via_signed_webhook_activates_plan(client, billing_test_mode):
    headers = await register_and_login(client, "bill_pro")
    checkout = await _pro(client, headers)
    # Nothing is paid until a verified provider event arrives.
    assert (await client.get(f"{BILL}/overview", headers=headers)).json()["source"] == "free"
    outcomes = await complete(client, headers, checkout["url"])
    assert set(outcomes) <= {"processed"}
    overview = (await client.get(f"{BILL}/overview", headers=headers)).json()
    assert overview["source"] == "subscription" and overview["plan"]["key"] == "pro"
    assert overview["subscription"]["status"] == "active" and overview["subscription"]["plan_key"] == "pro"
    invoices = (await client.get(f"{BILL}/invoices", headers=headers)).json()
    assert len(invoices) == 1 and invoices[0]["status"] == "paid" and invoices[0]["total_cents"] == 2000
    payments = (await client.get(f"{BILL}/payments", headers=headers)).json()
    assert len(payments) == 1 and payments[0]["status"] == "succeeded"
    # A second checkout while subscribed is refused (use change plan).
    again = await client.post(f"{BILL}/checkout", json={"plan_key": "pro", "interval": "month"}, headers=headers)
    assert again.status_code == 409


async def test_webhook_signature_required_and_replay_is_idempotent(client, billing_test_mode, db_session):
    settings = billing_test_mode
    bad = await client.post(f"{BILL}/webhooks/test", content=b"{}", headers={"Stripe-Signature": "t=1,v1=00"})
    assert bad.status_code == 401
    missing = await client.post(f"{BILL}/webhooks/test", content=b"{}")
    assert missing.status_code == 401
    # Authentic body, tampered afterwards -> rejected.
    body, headers = signed(settings, event("evt_tamper", "invoice.paid", {"id": "in_x"}))
    tampered = await client.post(f"{BILL}/webhooks/test", content=body + b" ", headers=headers)
    assert tampered.status_code == 401
    # Wrong provider name is not accepted.
    other = await client.post(f"{BILL}/webhooks/stripe", content=body, headers=headers)
    assert other.status_code == 503

    user_headers = await register_and_login(client, "bill_replay")
    checkout = await _pro(client, user_headers)
    await complete(client, user_headers, checkout["url"])
    count = len((await db_session.execute(select(Payment))).scalars().all())
    stored = (await db_session.execute(select(BillingEvent).where(BillingEvent.event_type == "invoice.paid"))).scalars().first()
    body = json.dumps(stored.payload).encode()
    from app.billing.test_provider import TestProvider
    replay = await client.post(f"{BILL}/webhooks/test", content=body,
                               headers={"Stripe-Signature": TestProvider(settings).sign_payload(body)})
    assert replay.status_code == 200 and replay.json()["status"] == "duplicate"
    db_session.expire_all()
    assert len((await db_session.execute(select(Payment))).scalars().all()) == count
    assert len((await db_session.execute(select(Invoice))).scalars().all()) == 1


async def test_confirmation_for_unknown_checkout_is_rejected_not_applied(client, billing_test_mode, db_session):
    settings = billing_test_mode
    headers = await register_and_login(client, "bill_forged")
    await _pro(client, headers)  # creates the account + customer
    from app.repositories.billing_repository import BillingRepository
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    account = await BillingRepository(db_session).account_for_user(me["id"])
    forged = event("evt_forged_1", "checkout.session.completed",
                   {"id": "cs_test_not_ours", "customer": account.provider_customer_id, "mode": "payment",
                    "payment_intent": "pi_x", "amount_total": 1, "currency": "usd", "payment_status": "paid"})
    body, hdr = signed(settings, forged)
    response = await client.post(f"{BILL}/webhooks/test", content=body, headers=hdr)
    assert response.status_code == 200 and response.json()["status"] == "dead"
    assert (await client.get(f"{BILL}/overview", headers=headers)).json()["source"] == "free"


async def test_failed_processing_is_retried_then_succeeds(client, billing_test_mode, db_session, monkeypatch):
    from app.services import billing_state_service as state
    from app.services.billing_webhook_service import BillingWebhookService

    headers = await register_and_login(client, "bill_retry")
    checkout = await _pro(client, headers)
    real = state.BillingStateService.apply_subscription
    calls = {"n": 0}

    async def flaky(self, *a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient database hiccup")
        return await real(self, *a, **k)

    monkeypatch.setattr(state.BillingStateService, "apply_subscription", flaky)
    outcomes = await complete(client, headers, checkout["url"])
    assert "failed" in outcomes
    assert (await client.get(f"{BILL}/overview", headers=headers)).json()["source"] == "free"
    failed = (await db_session.execute(select(BillingEvent).where(BillingEvent.status == "failed"))).scalars().all()
    assert failed and failed[0].next_retry_at is not None and failed[0].attempts == 1
    # Make the event due and run the retry sweep.
    for item in failed:
        item.next_retry_at = None
    await db_session.commit()
    attempted = await BillingWebhookService(db_session).process_due()
    assert attempted >= 1
    assert (await client.get(f"{BILL}/overview", headers=headers)).json()["subscription"]["status"] == "active"


async def test_cancel_at_period_end_and_resume(client, billing_test_mode):
    headers = await register_and_login(client, "bill_cancel")
    await complete(client, headers, (await _pro(client, headers))["url"])
    canceled = (await client.post(f"{BILL}/subscription/cancel", json={"immediately": False}, headers=headers)).json()
    assert canceled["subscription"]["cancel_at_period_end"] is True and canceled["source"] == "subscription"
    resumed = (await client.post(f"{BILL}/subscription/resume", headers=headers)).json()
    assert resumed["subscription"]["cancel_at_period_end"] is False
    now = (await client.post(f"{BILL}/subscription/cancel", json={"immediately": True}, headers=headers)).json()
    assert now["subscription"]["status"] == "canceled"
    assert now["source"] == "free" and now["plan"]["key"] == "free"  # falls back to Free immediately


async def test_invoice_download_is_owner_scoped_and_escaped(client, billing_test_mode, db_session):
    a = await register_and_login(client, "bill_inv_a")
    b = await register_and_login(client, "bill_inv_b")
    await complete(client, a, (await _pro(client, a))["url"])
    invoice = (await client.get(f"{BILL}/invoices", headers=a)).json()[0]
    html = await client.get(f"{BILL}/invoices/{invoice['id']}/download", headers=a)
    assert html.status_code == 200 and "attachment" in html.headers["content-disposition"]
    assert "default-src 'none'" in html.headers["content-security-policy"]
    as_json = await client.get(f"{BILL}/invoices/{invoice['id']}/download?format=json", headers=a)
    assert as_json.json()["total_cents"] == 2000
    # Another user cannot read it (404, not 403: existence is not disclosed).
    assert (await client.get(f"{BILL}/invoices/{invoice['id']}/download", headers=b)).status_code == 404
    assert (await client.get(f"{BILL}/invoices", headers=b)).json() == []


async def test_payment_failure_and_past_due_notify_the_payer_once(client, billing_test_mode, db_session):
    from datetime import datetime, timezone

    from app.billing.base import SubscriptionSnapshot
    from app.domain.billing.models import BillingAccount, Subscription
    from app.domain.notifications.models import Notification
    from app.services.billing_state_service import BillingStateService
    from tests.platform_helpers import user_id_of

    headers = await register_and_login(client, "bill_dunning")
    uid = await user_id_of(client, headers)
    await complete(client, headers, (await _pro(client, headers))["url"])
    account = (await db_session.execute(select(BillingAccount).where(BillingAccount.user_id == uid))).scalar_one()
    sub = (await db_session.execute(select(Subscription).where(Subscription.account_id == account.id))).scalar_one()
    state = BillingStateService(db_session)

    async def kinds():
        rows = await db_session.execute(select(Notification.kind).where(Notification.user_id == uid))
        return sorted(k for k in rows.scalars() if k.startswith("billing."))

    data = {"payment_id": "pi_dunning", "amount_cents": 2000, "currency": "usd", "failure_code": "card_declined"}
    await state.upsert_payment(account, account.provider, data, status="failed")
    await state.upsert_payment(account, account.provider, data, status="failed")  # replay: no second notice
    assert await kinds() == ["billing.payment_failed"]

    snap = SubscriptionSnapshot(
        subscription_id=sub.provider_subscription_id, customer_id=account.provider_customer_id, status="past_due",
        price_id=None, quantity=1, interval="month", period_start=None, period_end=None,
    )
    await state.apply_subscription(account, snap, account.provider, event_at=datetime.now(timezone.utc))
    await state.apply_subscription(account, snap, account.provider, event_at=datetime.now(timezone.utc))
    assert await kinds() == ["billing.past_due", "billing.payment_failed"]

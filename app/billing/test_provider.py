"""Test-mode provider: no network, no money.

Outbound calls are deterministic and stateless (the lifecycle service
passes the local snapshot, which this provider edits). Checkout is
"completed" by ``build_completion_events`` -- which emits Stripe-shaped
events that the caller must sign and deliver through the REAL webhook
pipeline, so signature verification, idempotency and reconciliation are
exercised exactly as with Stripe. Never selectable in production
(app/core/config.py)."""
import json
import time
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app.billing import signing
from app.billing.base import (
    CheckoutSession, NormalizedEvent, PaymentProvider, RawEvent, SubscriptionSnapshot,
)
from app.billing.stripe_wire import normalize_stripe_event, parse_raw_event
from app.core.config import Settings

import base64
import hashlib


def _webhook_secret(settings: Settings) -> str:
    """Per-deployment secret derived from APP_SECRET_KEY under its own
    purpose label (never the raw key)."""
    digest = hashlib.sha256(f"ai-agent-platform/billing-test-webhook/v1/{settings.app_secret_key}".encode()).digest()
    return base64.urlsafe_b64encode(digest).decode()


def _id(prefix: str) -> str:
    return f"{prefix}_test_{uuid.uuid4().hex[:18]}"


class TestProvider(PaymentProvider):
    __test__ = False  # not a pytest class
    name = "test"

    def __init__(self, settings: Settings):
        self._settings = settings
        self._secret = _webhook_secret(settings)

    # --- outbound -----------------------------------------------------
    async def create_customer(self, *, email, metadata, idempotency_key):
        return "cus_test_" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:16]

    async def create_subscription_checkout(self, *, customer_id, price_id, quantity, trial_days, metadata,
                                           success_url, cancel_url, idempotency_key):
        sid = "cs_test_" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:20]
        return CheckoutSession(sid, f"{success_url.split('?')[0]}/test-checkout?session={sid}")

    async def create_payment_checkout(self, *, customer_id, name, amount_cents, currency, metadata,
                                      success_url, cancel_url, idempotency_key):
        sid = "cs_test_" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:20]
        return CheckoutSession(sid, f"{success_url.split('?')[0]}/test-checkout?session={sid}")

    async def create_recurring_checkout(self, *, customer_id, name, amount_cents, currency, interval, trial_days,
                                        metadata, success_url, cancel_url, idempotency_key):
        sid = "cs_test_" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:20]
        return CheckoutSession(sid, f"{success_url.split('?')[0]}/test-checkout?session={sid}")

    async def create_portal_session(self, *, customer_id, return_url):
        return return_url  # no hosted portal in test mode; the app's own page is the portal

    async def update_subscription(self, *, subscription_id, price_id, quantity, prorate, idempotency_key, local):
        return replace(local, price_id=price_id, quantity=quantity)

    async def set_cancel_at_period_end(self, *, subscription_id, cancel, idempotency_key, local):
        return replace(local, cancel_at_period_end=cancel)

    async def cancel_subscription_now(self, *, subscription_id, idempotency_key, local):
        return replace(local, status="canceled", canceled_at=datetime.now(timezone.utc), cancel_at_period_end=False)

    async def retrieve_subscription(self, *, subscription_id, local):
        return local

    async def refund_payment(self, *, payment_id, amount_cents, reason, idempotency_key):
        return "re_test_" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:16]

    # --- inbound ------------------------------------------------------
    def verify_webhook(self, payload, signature_header):
        signing.verify(payload, signature_header, self._secret, self._settings.billing_webhook_tolerance_seconds)
        return parse_raw_event(payload)

    def normalize(self, event):
        return normalize_stripe_event(event)

    # --- test-mode delivery helpers ----------------------------------
    def sign_payload(self, payload: bytes) -> str:
        return signing.sign(payload, self._secret)

    def build_completion_events(
        self, *, session_id: str, customer_id: str, mode: str, price_id: str | None = None,
        quantity: int = 1, interval: str = "month", amount_cents: int = 0, currency: str = "USD",
        metadata: dict | None = None, trial_days: int = 0,
    ) -> list[bytes]:
        """Wire bodies for what Stripe would deliver after a successful checkout."""
        now = int(time.time())
        meta = metadata or {}
        seq = uuid.uuid4().hex[:12]

        def event(kind: str, obj: dict) -> bytes:
            return json.dumps({"id": f"evt_test_{seq}_{kind.replace('.', '_')}", "type": kind, "created": now,
                               "data": {"object": obj}}).encode()

        if mode == "payment":
            pi = _id("pi")
            return [
                event("payment_intent.succeeded", {"id": pi, "customer": customer_id, "amount": amount_cents,
                                                   "amount_received": amount_cents, "currency": currency.lower()}),
                event("checkout.session.completed", {"id": session_id, "customer": customer_id, "mode": "payment",
                                                     "payment_intent": pi, "amount_total": amount_cents,
                                                     "currency": currency.lower(), "payment_status": "paid"}),
            ]
        sub_id = _id("sub")
        days = 365 if interval == "year" else 30
        status = "trialing" if trial_days else "active"
        sub = {
            "id": sub_id, "customer": customer_id, "status": status, "metadata": meta,
            "current_period_start": now, "current_period_end": now + days * 86400,
            "trial_end": now + trial_days * 86400 if trial_days else None, "cancel_at_period_end": False,
            "items": {"data": [{"id": _id("si"), "quantity": quantity,
                                "price": {"id": price_id, "recurring": {"interval": interval}}}]},
        }
        inv_id, pi = _id("in"), _id("pi")
        total = amount_cents * quantity if not trial_days else 0
        invoice = {
            "id": inv_id, "customer": customer_id, "subscription": sub_id, "number": f"TEST-{seq[:6].upper()}",
            "status": "paid", "currency": currency.lower(), "subtotal": total, "tax": 0, "total": total,
            "amount_paid": total, "period_start": now, "period_end": now + days * 86400, "created": now,
            "payment_intent": pi if total else None, "status_transitions": {"paid_at": now},
            "parent": {"subscription_details": {"subscription": sub_id, "metadata": meta}},
            "lines": {"data": [{"description": f"Subscription ({interval})", "amount": total, "quantity": quantity}]},
        }
        out = [event("customer.subscription.created", sub), event("invoice.paid", invoice)]
        if total:
            out.append(event("payment_intent.succeeded", {"id": pi, "customer": customer_id, "invoice": inv_id,
                                                          "amount": total, "amount_received": total,
                                                          "currency": currency.lower()}))
        out.append(event("checkout.session.completed", {"id": session_id, "customer": customer_id, "mode": "subscription",
                                                        "subscription": sub_id, "payment_status": "paid"}))
        return out

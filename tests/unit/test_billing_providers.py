"""Phase 14: provider layer -- signature scheme, Stripe REST client, wire
normalization and startup configuration guards. No network."""
import json
import time

import httpx
import pytest

from app.billing import signing
from app.billing.base import PaymentProviderError, WebhookSignatureError
from app.billing.stripe_provider import StripeProvider, flatten
from app.billing.stripe_wire import normalize_stripe_event, parse_raw_event
from app.core.config import Settings, ensure_valid_runtime_config, get_settings

SECRET = "whsec_unit_test_secret"


def test_signature_roundtrip_and_rejections():
    body = b'{"id":"evt_1"}'
    header = signing.sign(body, SECRET)
    signing.verify(body, header, SECRET, 300)
    with pytest.raises(WebhookSignatureError):
        signing.verify(body + b"x", header, SECRET, 300)             # tampered body
    with pytest.raises(WebhookSignatureError):
        signing.verify(body, header, "other-secret", 300)             # wrong secret
    with pytest.raises(WebhookSignatureError):
        signing.verify(body, None, SECRET, 300)                       # missing
    with pytest.raises(WebhookSignatureError):
        signing.verify(body, "garbage", SECRET, 300)                  # malformed
    old = signing.sign(body, SECRET, timestamp=int(time.time()) - 3600)
    with pytest.raises(WebhookSignatureError):
        signing.verify(body, old, SECRET, 300)                        # replay outside tolerance
    # A second, valid v1 among several is accepted (secret rotation).
    rotated = signing.sign(body, SECRET).replace("v1=", "v1=deadbeef,v1=", 1)
    signing.verify(body, rotated, SECRET, 300)


def test_form_encoding_of_nested_values():
    pairs = dict(flatten({"mode": "subscription", "line_items": [{"price": "p", "quantity": 2}],
                          "metadata": {"a": "b"}, "cancel_at_period_end": True, "skip": None}))
    assert pairs == {"mode": "subscription", "line_items[0][price]": "p", "line_items[0][quantity]": "2",
                     "metadata[a]": "b", "cancel_at_period_end": "true"}


def _settings(**kw) -> Settings:
    base = get_settings().model_copy(update={"billing_provider": "stripe", "stripe_secret_key": "sk_test_abc",
                                             "stripe_webhook_secret": SECRET, **kw})
    return base


async def test_stripe_client_sends_idempotency_key_and_never_leaks_errors():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/refunds":
            return httpx.Response(402, json={"error": {"code": "card_declined", "message": "Your card was declined.",
                                                       "secret": "sk_test_abc"}})
        return httpx.Response(200, json={"id": "cus_123"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = StripeProvider(_settings(), client=client)
    assert await provider.create_customer(email="a@b.c", metadata={"account_id": "1"}, idempotency_key="cust:1") == "cus_123"
    request = seen[0]
    assert request.headers["Idempotency-Key"] == "cust:1" and request.headers["Authorization"] == "Bearer sk_test_abc"
    assert b"metadata%5Baccount_id%5D=1" in request.content
    with pytest.raises(PaymentProviderError) as raised:
        await provider.refund_payment(payment_id="pi_1", amount_cents=100, reason="r", idempotency_key="rf:1")
    assert "sk_test" not in str(raised.value) and "declined" in str(raised.value)


async def test_stripe_retries_server_errors_with_same_idempotency_key():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.headers["Idempotency-Key"])
        return httpx.Response(503) if len(calls) < 3 else httpx.Response(200, json={"id": "cus_ok"})

    provider = StripeProvider(_settings(), client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await provider.create_customer(email=None, metadata={}, idempotency_key="k-1") == "cus_ok"
    assert calls == ["k-1"] * 3


def test_live_key_is_refused_unless_explicitly_allowed():
    with pytest.raises(PaymentProviderError):
        StripeProvider(_settings(stripe_secret_key="sk_live_abc"))
    with pytest.raises(RuntimeError, match="BILLING_ALLOW_LIVE"):
        ensure_valid_runtime_config(_settings(stripe_secret_key="sk_live_abc"))
    ensure_valid_runtime_config(_settings(stripe_secret_key="sk_live_abc", billing_allow_live=True))


def test_startup_validation_of_billing_configuration():
    with pytest.raises(RuntimeError, match="STRIPE_WEBHOOK_SECRET"):
        ensure_valid_runtime_config(_settings(stripe_webhook_secret=None))
    with pytest.raises(RuntimeError, match="not allowed"):
        ensure_valid_runtime_config(get_settings().model_copy(update={"billing_provider": "test", "environment": "production"}))
    with pytest.raises(RuntimeError, match="BILLING_PROVIDER"):
        ensure_valid_runtime_config(get_settings().model_copy(update={"billing_provider": "paypal"}))


def test_subscription_period_read_from_item_in_new_api_versions():
    event = {"id": "evt_1", "type": "customer.subscription.updated", "created": 1_700_000_000, "data": {"object": {
        "id": "sub_1", "customer": "cus_1", "status": "active", "metadata": {"account_id": "7"},
        "items": {"data": [{"quantity": 3, "current_period_start": 1_700_000_000, "current_period_end": 1_702_592_000,
                            "price": {"id": "price_1", "recurring": {"interval": "month"}}}]}}}}
    [normalized] = normalize_stripe_event(parse_raw_event(json.dumps(event).encode()))
    snap = normalized.subscription
    assert (snap.quantity, snap.price_id, snap.interval) == (3, "price_1", "month")
    assert snap.period_end.year == 2023 and normalized.kind == "subscription.updated"


def test_unhandled_event_types_normalize_to_nothing():
    event = {"id": "evt_2", "type": "customer.created", "created": 1, "data": {"object": {"id": "cus_1"}}}
    assert normalize_stripe_event(parse_raw_event(json.dumps(event).encode())) == []

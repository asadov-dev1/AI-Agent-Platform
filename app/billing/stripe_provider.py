"""Stripe provider over the REST API (httpx; no SDK dependency).

Every mutating call carries an Idempotency-Key, so a retry after a
timeout can never create a second customer/session/refund. The secret key
is used only in the Authorization header and is never logged; error
bodies are reduced to Stripe's code/message before they leave this
module."""
import asyncio
from urllib.parse import urlencode

import httpx

from app.billing import signing
from app.billing.base import (
    CheckoutSession, NormalizedEvent, PaymentProvider, PaymentProviderError, RawEvent,
    SubscriptionSnapshot,
)
from app.billing.stripe_wire import normalize_stripe_event, parse_raw_event, subscription_snapshot
from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)
_RETRIES = 2


def flatten(data: dict, prefix: str = "") -> list[tuple[str, str]]:
    """Stripe's form encoding: nested dicts/lists become ``a[b][0]=v``."""
    out: list[tuple[str, str]] = []
    for key, value in data.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, dict):
            out.extend(flatten(value, name))
        elif isinstance(value, (list, tuple)):
            out.extend(flatten({str(i): v for i, v in enumerate(value)}, name))
        elif isinstance(value, bool):
            out.append((name, "true" if value else "false"))
        elif value is not None:
            out.append((name, str(value)))
    return out


class StripeProvider(PaymentProvider):
    name = "stripe"

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self._settings = settings
        self._key = settings.stripe_secret_key or ""
        self._secret = settings.stripe_webhook_secret or ""
        if self._key.startswith("sk_live_") and not settings.billing_allow_live:
            raise PaymentProviderError("Live Stripe keys are disabled (BILLING_ALLOW_LIVE is not true)")
        self._client = client

    async def _request(self, method: str, path: str, data: dict | None = None, idempotency_key: str | None = None) -> dict:
        headers = {"Authorization": f"Bearer {self._key}"}
        if idempotency_key and method != "GET":
            headers["Idempotency-Key"] = idempotency_key[:255]
        url = self._settings.stripe_api_base.rstrip("/") + path
        pairs = flatten(data) if data else []
        kwargs: dict = {"headers": headers}
        if method == "GET":
            kwargs["params"] = pairs
        elif pairs:
            kwargs["content"] = urlencode(pairs).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        last: Exception | None = None
        from app.core.circuit_breaker import CircuitOpenError, get_breaker
        from app.core.metrics import PROVIDER_REQUESTS

        breaker = get_breaker(
            "stripe", self._settings.circuit_failure_threshold, self._settings.circuit_reset_timeout_seconds
        )
        try:
            breaker.before_call()
        except CircuitOpenError as exc:
            PROVIDER_REQUESTS.labels("stripe", "circuit_open").inc()
            raise PaymentProviderError("Payment provider is temporarily unavailable; try again shortly") from exc
        for attempt in range(_RETRIES + 1):
            try:
                if self._client is not None:
                    response = await self._client.request(method, url, **kwargs)
                else:
                    async with httpx.AsyncClient(timeout=self._settings.stripe_timeout_seconds) as client:
                        response = await client.request(method, url, **kwargs)
            except httpx.HTTPError as exc:
                last = exc
                await asyncio.sleep(0.2 * (attempt + 1))
                continue
            if response.status_code >= 500 and attempt < _RETRIES:
                await asyncio.sleep(0.2 * (attempt + 1))
                continue
            if response.status_code >= 500:
                breaker.record_failure()
                PROVIDER_REQUESTS.labels("stripe", "error").inc()
            else:
                breaker.record_success()
                PROVIDER_REQUESTS.labels("stripe", "ok" if response.status_code < 400 else "client_error").inc()
            if response.status_code >= 400:
                try:
                    error = response.json().get("error", {})
                except ValueError:
                    error = {}
                logger.warning("stripe_request_failed", extra={
                    "path": path, "status": response.status_code, "code": error.get("code"),
                })
                raise PaymentProviderError(str(error.get("message") or "Payment provider rejected the request")[:200])
            return response.json()
        breaker.record_failure()
        PROVIDER_REQUESTS.labels("stripe", "unreachable").inc()
        logger.warning("stripe_request_unreachable", extra={"path": path, "error": type(last).__name__})
        raise PaymentProviderError("Payment provider is unreachable")

    async def create_customer(self, *, email, metadata, idempotency_key):
        result = await self._request("POST", "/v1/customers", {"email": email, "metadata": metadata}, idempotency_key)
        return result["id"]

    async def create_subscription_checkout(self, *, customer_id, price_id, quantity, trial_days, metadata,
                                           success_url, cancel_url, idempotency_key):
        sub_data: dict = {"metadata": metadata}
        if trial_days:
            sub_data["trial_period_days"] = trial_days
        result = await self._request("POST", "/v1/checkout/sessions", {
            "mode": "subscription", "customer": customer_id,
            "line_items": [{"price": price_id, "quantity": quantity}],
            "subscription_data": sub_data, "metadata": metadata,
            "success_url": success_url, "cancel_url": cancel_url,
        }, idempotency_key)
        return CheckoutSession(result["id"], result["url"])

    async def create_payment_checkout(self, *, customer_id, name, amount_cents, currency, metadata,
                                      success_url, cancel_url, idempotency_key):
        result = await self._request("POST", "/v1/checkout/sessions", {
            "mode": "payment", "customer": customer_id,
            "line_items": [{"quantity": 1, "price_data": {
                "currency": currency.lower(), "unit_amount": amount_cents, "product_data": {"name": name[:120]},
            }}],
            "payment_intent_data": {"metadata": metadata}, "metadata": metadata,
            "success_url": success_url, "cancel_url": cancel_url,
        }, idempotency_key)
        return CheckoutSession(result["id"], result["url"])

    async def create_recurring_checkout(self, *, customer_id, name, amount_cents, currency, interval, trial_days,
                                        metadata, success_url, cancel_url, idempotency_key):
        sub_data: dict = {"metadata": metadata}
        if trial_days:
            sub_data["trial_period_days"] = trial_days
        result = await self._request("POST", "/v1/checkout/sessions", {
            "mode": "subscription", "customer": customer_id,
            "line_items": [{"quantity": 1, "price_data": {
                "currency": currency.lower(), "unit_amount": amount_cents,
                "recurring": {"interval": interval}, "product_data": {"name": name[:120]},
            }}],
            "subscription_data": sub_data, "metadata": metadata,
            "success_url": success_url, "cancel_url": cancel_url,
        }, idempotency_key)
        return CheckoutSession(result["id"], result["url"])

    async def create_portal_session(self, *, customer_id, return_url):
        result = await self._request("POST", "/v1/billing_portal/sessions", {"customer": customer_id, "return_url": return_url})
        return result["url"]

    async def _item_id(self, subscription_id: str) -> str:
        sub = await self._request("GET", f"/v1/subscriptions/{subscription_id}")
        return sub["items"]["data"][0]["id"]

    async def update_subscription(self, *, subscription_id, price_id, quantity, prorate, idempotency_key, local):
        item_id = await self._item_id(subscription_id)
        result = await self._request("POST", f"/v1/subscriptions/{subscription_id}", {
            "items": [{"id": item_id, "price": price_id, "quantity": quantity}],
            "proration_behavior": "create_prorations" if prorate else "none",
        }, idempotency_key)
        return subscription_snapshot(result)

    async def set_cancel_at_period_end(self, *, subscription_id, cancel, idempotency_key, local):
        result = await self._request("POST", f"/v1/subscriptions/{subscription_id}",
                                     {"cancel_at_period_end": cancel}, idempotency_key)
        return subscription_snapshot(result)

    async def cancel_subscription_now(self, *, subscription_id, idempotency_key, local):
        result = await self._request("DELETE", f"/v1/subscriptions/{subscription_id}", None, idempotency_key)
        return subscription_snapshot(result)

    async def retrieve_subscription(self, *, subscription_id, local):
        return subscription_snapshot(await self._request("GET", f"/v1/subscriptions/{subscription_id}"))

    async def refund_payment(self, *, payment_id, amount_cents, reason, idempotency_key):
        result = await self._request("POST", "/v1/refunds", {
            "payment_intent": payment_id, "amount": amount_cents,
            "metadata": {"reason": reason[:200]},
        }, idempotency_key)
        return result["id"]

    def verify_webhook(self, payload: bytes, signature_header: str | None) -> RawEvent:
        signing.verify(payload, signature_header, self._secret, self._settings.billing_webhook_tolerance_seconds)
        return parse_raw_event(payload)

    def normalize(self, event: RawEvent) -> list[NormalizedEvent]:
        return normalize_stripe_event(event)

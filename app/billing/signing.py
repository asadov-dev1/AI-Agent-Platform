"""Webhook signature scheme (Stripe-compatible: ``t=<unix>,v1=<hex hmac>``).

HMAC-SHA256 over ``"<t>.<raw body>"``, compared in constant time, with a
timestamp tolerance that bounds replay of a captured delivery."""
import hashlib
import hmac
import time

from app.billing.base import WebhookSignatureError


def sign(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    ts = int(time.time()) if timestamp is None else timestamp
    mac = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def verify(payload: bytes, header: str | None, secret: str, tolerance_seconds: int, now: float | None = None) -> None:
    if not header or not secret:
        raise WebhookSignatureError("missing signature")
    timestamp: int | None = None
    candidates: list[str] = []
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            try:
                timestamp = int(value)
            except ValueError:
                raise WebhookSignatureError("malformed signature") from None
        elif key == "v1":
            candidates.append(value)
    if timestamp is None or not candidates:
        raise WebhookSignatureError("malformed signature")
    if abs((time.time() if now is None else now) - timestamp) > tolerance_seconds:
        raise WebhookSignatureError("signature timestamp outside tolerance")
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, c) for c in candidates):
        raise WebhookSignatureError("signature mismatch")

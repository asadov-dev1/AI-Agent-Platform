"""Verification of signed webhook deliveries.

The platform signs ``f"{timestamp}.{raw_body}"`` with HMAC-SHA256 and the
endpoint secret, and sends ``X-Webhook-Signature: t=<ts>,v1=<hex>``.
Verify against the RAW request body (before JSON parsing), reject stale
timestamps, and de-duplicate on ``X-Webhook-Id`` (retries and redeliveries
reuse it).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any

from .errors import AIAgentError

DEFAULT_TOLERANCE_SECONDS = 300


class WebhookVerificationError(AIAgentError):
    pass


def compute_signature(secret: str, timestamp: int, body: bytes) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, header: str, body: bytes | str, *,
                     tolerance: int = DEFAULT_TOLERANCE_SECONDS, now: float | None = None) -> bool:
    raw = body.encode() if isinstance(body, str) else body
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        ts = int(parts["t"])
        candidate = parts["v1"]
    except (KeyError, ValueError):
        return False
    if abs((time.time() if now is None else now) - ts) > tolerance:
        return False
    return hmac.compare_digest(compute_signature(secret, ts, raw), candidate)


def construct_event(secret: str, header: str, body: bytes | str, **kw: Any) -> dict[str, Any]:
    """Verifies and parses a delivery; raises ``WebhookVerificationError``."""
    if not verify_signature(secret, header, body, **kw):
        raise WebhookVerificationError("Invalid webhook signature or timestamp outside tolerance")
    return json.loads(body)

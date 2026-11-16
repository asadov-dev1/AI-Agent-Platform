"""Shared helpers for the Phase 14 (billing) tests."""
import json
import time

import pytest

from app.billing.test_provider import TestProvider
from app.core.config import get_settings

BILL = "/api/v1/billing"


@pytest.fixture
def billing_test_mode(monkeypatch):
    """BILLING_PROVIDER=test: in-process provider, no network, no money."""
    settings = get_settings()
    monkeypatch.setattr(settings, "billing_provider", "test")
    return settings


async def complete(client, headers, checkout_url: str) -> list[str]:
    session_id = checkout_url.split("session=")[1]
    response = await client.post(f"{BILL}/test/complete", json={"session_id": session_id}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["events"]


def signed(settings, body: dict) -> tuple[bytes, dict]:
    payload = json.dumps(body).encode()
    provider = TestProvider(settings)
    return payload, {"Stripe-Signature": provider.sign_payload(payload), "Content-Type": "application/json"}


def event(event_id: str, kind: str, obj: dict) -> dict:
    return {"id": event_id, "type": kind, "created": int(time.time()), "data": {"object": obj}}

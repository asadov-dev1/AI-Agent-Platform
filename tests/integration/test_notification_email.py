"""Email notification channel through the real API, service and database.
Only the SMTP transport (``_send_blocking``) is replaced."""
import re
from datetime import datetime, timezone

import pytest

from app.core.config import get_settings
from app.database.session import new_worker_session_context
from app.domain.proactive.models import NotificationPreference
from app.services import email_service
from app.services import proactive_service as ps
from tests.platform_helpers import register_and_login, user_id_of

PREFS = "/api/v1/proactive/notification-preferences"


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(get_settings(), "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(get_settings(), "smtp_from_address", "noreply@test.invalid")
    monkeypatch.setattr(email_service, "_send_blocking", lambda to, subject, body: sent.append((to, subject, body)))
    return sent


async def _verify(client, h, outbox, address="me@example.com"):
    r = await client.post(f"{PREFS}/email", headers=h, json={"address": address})
    assert r.status_code == 200, r.text
    await email_service.drain(5)
    code = re.search(r"\b(\d{6})\b", outbox[-1][2]).group(1)
    r = await client.post(f"{PREFS}/email/verify", headers=h, json={"code": code})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_email_unavailable_without_smtp(independent_session_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "smtp_host", None)
    client = independent_session_client
    h = await register_and_login(client, "mail0")
    assert (await client.get(PREFS, headers=h)).json()["email_available"] is False
    r = await client.post(f"{PREFS}/email", headers=h, json={"address": "a@example.com"})
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_verification_flow_resend_throttle_and_attempt_cap(independent_session_client, outbox):
    client = independent_session_client
    h = await register_and_login(client, "mail1")
    uid = await user_id_of(client, h)
    assert (await client.post(f"{PREFS}/email", headers=h, json={"address": "bad address"})).status_code == 422
    r = await client.post(f"{PREFS}/email", headers=h, json={"address": "me@example.com"})
    assert r.status_code == 200 and r.json()["email_verified"] is False
    await email_service.drain(5)
    assert len(outbox) == 1 and outbox[0][0] == "me@example.com"
    # Resend throttled.
    assert (await client.post(f"{PREFS}/email", headers=h, json={"address": "me@example.com"})).status_code == 409
    # Wrong codes are counted and persisted despite the error response.
    real = re.search(r"\b(\d{6})\b", outbox[0][2]).group(1)
    wrong = f"{(int(real) + 1) % 1_000_000:06d}"
    for _ in range(ps.EMAIL_CODE_MAX_ATTEMPTS):
        assert (await client.post(f"{PREFS}/email/verify", headers=h, json={"code": wrong})).status_code in (400, 422)
    async with new_worker_session_context() as s:
        assert (await s.get(NotificationPreference, uid)).email_code_attempts == ps.EMAIL_CODE_MAX_ATTEMPTS
    # Cap reached: even the right code is refused now.
    r = await client.post(f"{PREFS}/email/verify", headers=h, json={"code": real})
    assert r.status_code in (400, 422)
    assert (await client.get(PREFS, headers=h)).json()["email_verified"] is False


@pytest.mark.asyncio
async def test_gated_delivery_severity_quiet_hours_and_removal(independent_session_client, outbox):
    client = independent_session_client
    h = await register_and_login(client, "mail2")
    other = await register_and_login(client, "mail3")
    uid = await user_id_of(client, h)
    body = await _verify(client, h, outbox)
    assert body["email_verified"] is True and body["email_address"] == "me@example.com"
    # The other user is unaffected.
    assert (await client.get(PREFS, headers=other)).json()["email_address"] is None
    r = await client.put(PREFS, headers=h, json={"email_enabled": True, "email_min_severity": "warning"})
    assert r.status_code == 200 and r.json()["email_verified"] is True  # PUT never touches the address
    outbox.clear()

    async def send(severity, title):
        async with new_worker_session_context() as s:
            action = await ps.SmartNotifier(s).send(uid, kind="monitor.triggered", severity=severity, title=title)
            await s.commit()
        await email_service.drain(5)
        return action

    assert await send("info", "low") == "deliver"
    assert await send("critical", "high") == "deliver"
    assert [m[1] for m in outbox] == ["[Critical] high"]

    # Quiet hours hold the notification -> no email either.
    now = datetime.now(timezone.utc)
    start = (now.hour * 60 + now.minute - 1) % 1440
    await client.put(PREFS, headers=h, json={"email_enabled": True, "quiet_enabled": True, "timezone": "UTC",
                                             "quiet_start_minute": start, "quiet_end_minute": (start + 120) % 1440,
                                             "critical_bypass_quiet": False})
    assert await send("critical", "held") == "hold"
    assert len(outbox) == 1

    # Removing the address stops email.
    r = await client.delete(f"{PREFS}/email", headers=h)
    assert r.json()["email_address"] is None and r.json()["email_enabled"] is False
    await client.put(PREFS, headers=h, json={"email_enabled": True})
    assert await send("critical", "after removal") == "deliver"
    assert len(outbox) == 1


def test_build_message_strips_header_injection():
    s = get_settings().model_copy(update={"smtp_from_address": "noreply@test.invalid"})
    msg = email_service.build_message(s, "a@example.com", "Hi\r\nBcc: evil@example.com", "body")
    assert "\n" not in msg["Subject"] and msg["Bcc"] is None

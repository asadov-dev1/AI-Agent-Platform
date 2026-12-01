"""Provider Management API: overview exposes no secrets, preferences are
validated against the server allow-list and are per-user."""
import pytest

from app.core.config import get_settings

pytestmark = pytest.mark.asyncio


async def _headers(client, username: str) -> dict:
    await client.post("/api/v1/auth/register", json={"username": username, "password": "hunter22222"})
    login = await client.post("/api/v1/auth/login", json={"username": username, "password": "hunter22222"})
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def test_requires_authentication(client):
    assert (await client.get("/api/v1/providers")).status_code in (401, 403)
    assert (await client.put("/api/v1/providers/preferences", json={})).status_code in (401, 403)


async def test_overview_has_status_and_no_secrets(client):
    headers = await _headers(client, "prov_overview")
    resp = await client.get("/api/v1/providers", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    settings = get_settings()
    text = resp.text
    for secret in (settings.openrouter_api_key, settings.groq_api_key):
        if secret:
            assert secret not in text
    assert "base_url" not in text and "api_key" not in text
    ids = {p["provider_id"] for p in body["providers"]}
    assert ids == {"openrouter", "groq"}
    assert all(p["circuit_state"] in ("closed", "half_open", "open") for p in body["providers"])
    assert body["preferences"]["default_model"] is None


async def test_preferences_validated_and_isolated(client):
    headers = await _headers(client, "prov_owner")
    other = await _headers(client, "prov_other")
    allowed = get_settings().openrouter_model

    bad = await client.put("/api/v1/providers/preferences", headers=headers, json={"default_model": "evil/unknown"})
    assert bad.status_code in (400, 422)
    bad_chain = await client.put(
        "/api/v1/providers/preferences", headers=headers, json={"fallback_models": ["evil/unknown"]}
    )
    assert bad_chain.status_code in (400, 422)
    extra = await client.put(
        "/api/v1/providers/preferences", headers=headers, json={"base_url": "http://attacker", "default_model": allowed}
    )
    assert extra.status_code == 422

    ok = await client.put(
        "/api/v1/providers/preferences", headers=headers, json={"default_model": allowed, "fallback_models": []}
    )
    assert ok.status_code == 200
    assert ok.json()["effective_default_model"] == allowed
    assert ok.json()["effective_fallback_models"] == []

    mine = (await client.get("/api/v1/providers/preferences", headers=headers)).json()
    theirs = (await client.get("/api/v1/providers/preferences", headers=other)).json()
    assert mine["default_model"] == allowed
    assert theirs["default_model"] is None and theirs["fallback_models"] is None

"""CORS preflight coverage and the token-protected Prometheus endpoint."""
import pytest

from app.core.config import get_settings
from tests.platform_helpers import register_and_login

ORIGIN = "http://localhost:3000"


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "PATCH", "DELETE"])
async def test_preflight_allows_every_method_the_api_serves(client, method):
    if ORIGIN not in get_settings().cors_allowed_origins:
        pytest.skip("CORS_ALLOWED_ORIGINS does not include the dev origin in this environment")
    response = await client.options(
        "/api/v1/workspaces/1",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "authorization,content-type,last-event-id",
        },
    )
    assert response.status_code == 200, method
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert method in response.headers["access-control-allow-methods"]


async def test_preflight_allows_idempotency_key_on_upload(client):
    # The web client sends Idempotency-Key on file uploads and refunds; a
    # preflight that omits it makes the browser fail with "Failed to fetch".
    if ORIGIN not in get_settings().cors_allowed_origins:
        pytest.skip("CORS_ALLOWED_ORIGINS does not include the dev origin in this environment")
    response = await client.options(
        "/api/v1/projects/1/files",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,idempotency-key",
        },
    )
    assert response.status_code == 200
    assert "idempotency-key" in response.headers["access-control-allow-headers"].lower()


async def test_preflight_rejects_unknown_origin(client):
    response = await client.options(
        "/api/v1/workspaces/1",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "DELETE"},
    )
    assert "access-control-allow-origin" not in response.headers


async def test_metrics_endpoint_is_disabled_without_a_token(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "metrics_token", "")
    assert (await client.get("/metrics")).status_code == 404
    assert (
        await client.get("/metrics", headers={"Authorization": "Bearer anything"})
    ).status_code == 404


async def test_metrics_endpoint_requires_the_exact_token(client, monkeypatch):
    token = "scrape-token-0123456789abcdef"
    monkeypatch.setattr(get_settings(), "metrics_token", token)

    assert (await client.get("/metrics")).status_code == 401
    assert (
        await client.get("/metrics", headers={"Authorization": f"Bearer {token}x"})
    ).status_code == 401
    # A valid user JWT is not the scrape token.
    user_headers = await register_and_login(client, "prom_user")
    assert (await client.get("/metrics", headers=user_headers)).status_code == 401

    response = await client.get("/metrics", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    body = response.text
    assert "aiagent_users 1.0" in body
    assert "aiagent_outbox_oldest_pending_age_seconds 0.0" in body
    assert "aiagent_http_requests_total" in body
    # Labels are route templates: no raw path, id or username leaks.
    assert "prom_user" not in body


async def test_request_metrics_use_route_templates_not_raw_paths(client, monkeypatch):
    token = "scrape-token-0123456789abcdef"
    monkeypatch.setattr(get_settings(), "metrics_token", token)
    headers = await register_and_login(client, "prom_paths")
    await client.get("/api/v1/files/987654", headers=headers)
    await client.get("/definitely/not/a/route/424242")

    body = (await client.get("/metrics", headers={"Authorization": f"Bearer {token}"})).text
    assert 'route="/api/v1/files/{file_id}"' in body
    assert "987654" not in body and "424242" not in body
    assert 'route="unmatched"' in body


@pytest.mark.parametrize(
    "origin",
    [
        "moz-extension://0b6c8a1e-3f4d-4c2a-9e7b-5d1f2a3b4c5d",
        "chrome-extension://nadkolpjddbdhbmhhojbhnnoffengpdj",
        "null",
    ],
)
@pytest.mark.parametrize("path", ["/api/v1/extension/pairing", "/api/v1/extension/actions", "/api/v1/workspaces/1"])
async def test_browser_extension_origins_never_get_cors_access(client, origin, path):
    # The extension reaches the API through its host permission (Chrome and
    # Firefox both exempt such requests from CORS), so no extension origin is
    # ever allowlisted: not on the extension routes, not on ordinary routes.
    response = await client.options(
        path,
        headers={"Origin": origin, "Access-Control-Request-Method": "POST",
                 "Access-Control-Request-Headers": "authorization,content-type"},
    )
    # Starlette always sends a static allow-credentials header; without
    # allow-origin the browser refuses the request, which is what matters.
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers

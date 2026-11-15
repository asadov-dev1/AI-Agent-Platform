import pytest

pytestmark = pytest.mark.asyncio


async def _register_and_login(client, username: str) -> str:
    await client.post("/api/v1/auth/register", json={"username": username, "password": "hunter22222"})
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": "hunter22222"})
    return resp.json()["access_token"]


async def test_logout_revokes_token_immediately(client):
    token = await _register_and_login(client, "logout_user")
    headers = {"Authorization": f"Bearer {token}"}

    # Works before logout.
    before = await client.get("/api/v1/conversations", headers=headers)
    assert before.status_code == 200

    logout_resp = await client.post("/api/v1/auth/logout", headers=headers)
    assert logout_resp.status_code == 204

    # Same token, now rejected -- revoked before its natural expiry.
    after = await client.get("/api/v1/conversations", headers=headers)
    assert after.status_code == 401


async def test_logout_requires_authentication(client):
    resp = await client.post("/api/v1/auth/logout")
    assert resp.status_code in (401, 403)


async def test_revoking_one_token_does_not_affect_a_second_login(client):
    """Each login issues a distinct jti -- revoking one token must not
    revoke a different token for the same user."""
    await client.post(
        "/api/v1/auth/register", json={"username": "two_token_user", "password": "hunter22222"}
    )
    login1 = await client.post(
        "/api/v1/auth/login", json={"username": "two_token_user", "password": "hunter22222"}
    )
    login2 = await client.post(
        "/api/v1/auth/login", json={"username": "two_token_user", "password": "hunter22222"}
    )
    token1 = login1.json()["access_token"]
    token2 = login2.json()["access_token"]
    assert token1 != token2

    await client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {token1}"})

    revoked_check = await client.get(
        "/api/v1/conversations", headers={"Authorization": f"Bearer {token1}"}
    )
    still_valid_check = await client.get(
        "/api/v1/conversations", headers={"Authorization": f"Bearer {token2}"}
    )
    assert revoked_check.status_code == 401
    assert still_valid_check.status_code == 200


async def test_response_includes_security_headers(client):
    resp = await client.get("/health")
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"

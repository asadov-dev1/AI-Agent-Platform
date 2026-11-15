import pytest

pytestmark = pytest.mark.asyncio


async def _register_and_login(client, username: str) -> dict:
    await client.post("/api/v1/auth/register", json={"username": username, "password": "hunter22222"})
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": "hunter22222"})
    return resp.json()


async def test_login_returns_both_access_and_refresh_tokens(client):
    tokens = await _register_and_login(client, "refresh_user_a")
    assert "access_token" in tokens
    assert "refresh_token" in tokens
    assert tokens["access_token"] != tokens["refresh_token"]


async def test_refresh_issues_new_working_access_token(client):
    tokens = await _register_and_login(client, "refresh_user_b")

    refresh_resp = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert refresh_resp.status_code == 200
    new_tokens = refresh_resp.json()

    new_access = new_tokens["access_token"]
    check = await client.get(
        "/api/v1/conversations", headers={"Authorization": f"Bearer {new_access}"}
    )
    assert check.status_code == 200


async def test_refresh_rotates_to_a_new_refresh_token(client):
    tokens = await _register_and_login(client, "refresh_user_c")

    refresh_resp = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    new_tokens = refresh_resp.json()

    assert new_tokens["refresh_token"] != tokens["refresh_token"]


async def test_reusing_a_rotated_refresh_token_is_rejected(client):
    """Single-use enforcement: once rotated, the OLD refresh token
    must never work again."""
    tokens = await _register_and_login(client, "refresh_user_d")
    old_refresh_token = tokens["refresh_token"]

    first_refresh = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": old_refresh_token}
    )
    assert first_refresh.status_code == 200

    reuse_attempt = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": old_refresh_token}
    )
    assert reuse_attempt.status_code == 401


async def test_reusing_a_rotated_token_revokes_the_whole_family(client):
    """Replay of an already-rotated token must revoke EVERY token in
    that family -- including the newest, legitimately-rotated one --
    forcing a fresh login. This is the theft-detection behavior."""
    tokens = await _register_and_login(client, "refresh_user_e")
    old_refresh_token = tokens["refresh_token"]

    first_refresh = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": old_refresh_token}
    )
    latest_refresh_token = first_refresh.json()["refresh_token"]

    # Replay the OLD token -- triggers family-wide revocation.
    await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh_token})

    # The newest, otherwise-valid token must now ALSO be rejected.
    blocked = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": latest_refresh_token}
    )
    assert blocked.status_code == 401


async def test_refresh_with_unknown_token_is_rejected(client):
    resp = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": "not-a-real-token-at-all"}
    )
    assert resp.status_code == 401


async def test_refresh_rate_limited(client):
    tokens = await _register_and_login(client, "refresh_user_f")
    statuses = []
    for _ in range(10):
        resp = await client.post(
            "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        )
        statuses.append(resp.status_code)
    assert 429 in statuses

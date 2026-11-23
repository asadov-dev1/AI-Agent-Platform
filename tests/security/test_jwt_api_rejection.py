"""End-to-end JWT regression tests through the real HTTP stack.

The unit tests in tests/unit/test_security.py cover the verifier itself; these
prove that every authenticated surface (REST and SSE) goes through it, and that
the full register -> login -> refresh -> logout flow still works with PyJWT.
"""
import base64
import json
import time

import jwt

from app.core.config import get_settings
from tests.platform_helpers import PASSWORD, register_and_login, user_id_of


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def _forgeries(user_id: int, real_token: str) -> dict[str, str]:
    settings = get_settings()
    now = int(time.time())
    claims = {"sub": str(user_id), "jti": "forged", "iat": now, "exp": now + 600, "iss": "ai-agent-platform"}
    _, real_payload, real_sig = real_token.split(".")
    return {
        "alg_none": f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(claims)}.",
        "wrong_secret": jwt.encode(claims, "w" * 64, algorithm="HS256"),
        "other_hmac_alg": jwt.encode(claims, settings.app_secret_key, algorithm="HS512"),
        "header_swapped": f"{_b64({'alg': 'HS512', 'typ': 'JWT'})}.{real_payload}.{real_sig}",
        "payload_swapped": f"{real_token.split('.')[0]}.{_b64({**claims, 'sub': '1'})}.{real_sig}",
        "foreign_audience": jwt.encode({**claims, "aud": "other"}, settings.app_secret_key, algorithm=settings.jwt_algorithm),
        "expired": jwt.encode({**claims, "iat": now - 120, "exp": now - 60}, settings.app_secret_key,
                              algorithm=settings.jwt_algorithm),
        "garbage": "not-a-jwt",
    }


async def test_forged_tokens_are_refused_by_rest_and_sse_endpoints(client):
    headers = await register_and_login(client, "jwt_forgery_target")
    uid = await user_id_of(client, headers)
    real = headers["Authorization"].split()[1]
    for name, token in _forgeries(uid, real).items():
        bad = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/api/v1/auth/me", headers=bad)).status_code == 401, name
        assert (await client.get("/api/v1/conversations", headers=bad)).status_code == 401, name
        assert (await client.get("/api/v1/notifications/stream", headers=bad)).status_code == 401, name
    # The genuine token is unaffected.
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200


async def test_full_login_refresh_logout_flow_with_pyjwt(client):
    await client.post("/api/v1/auth/register", json={"username": "jwt_flow_user", "password": PASSWORD})
    login = (await client.post("/api/v1/auth/login", json={"username": "jwt_flow_user", "password": PASSWORD})).json()
    access, refresh = login["access_token"], login["refresh_token"]
    header = jwt.get_unverified_header(access)
    assert header["alg"] == get_settings().jwt_algorithm
    # Claims are unchanged from the previous library: sub/jti/iat/exp/iss, no aud.
    claims = jwt.decode(access, options={"verify_signature": False})
    assert {"sub", "jti", "iat", "exp", "iss"} <= claims.keys() and "aud" not in claims

    rotated = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
    assert rotated.status_code == 200, rotated.text
    new_access = rotated.json()["access_token"]
    assert new_access != access
    assert (await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_access}"})).status_code == 200
    # The used refresh token cannot be replayed.
    assert (await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})).status_code == 401

    # Logout revokes the presented access token immediately.
    fresh = (await client.post("/api/v1/auth/login", json={"username": "jwt_flow_user", "password": PASSWORD})).json()
    h = {"Authorization": f"Bearer {fresh['access_token']}"}
    out = await client.post("/api/v1/auth/logout", headers=h, json={"refresh_token": fresh["refresh_token"]})
    assert out.status_code in (200, 204), out.text
    assert (await client.get("/api/v1/auth/me", headers=h)).status_code == 401

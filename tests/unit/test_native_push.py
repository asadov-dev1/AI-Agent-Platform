import json

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.core.config import get_settings
from app.services import native_push

pytestmark = pytest.mark.asyncio


def _pem(key) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


@pytest.fixture(autouse=True)
def _clear_caches():
    native_push._fcm_cache.clear()
    native_push._apns_cache.clear()


async def test_disabled_without_credentials(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "fcm_service_account_file", None)
    monkeypatch.setattr(s, "apns_key_file", None)
    assert not native_push.fcm_enabled() and not native_push.apns_enabled()
    assert await native_push.send_fcm("t" * 30, "a", "b", "/x") == native_push.FAILED
    assert await native_push.send_apns("ab" * 32, "a", "b", "/x") == native_push.FAILED


async def test_fcm_wire_format_and_dead_token(monkeypatch, tmp_path):
    account = {
        "client_email": "svc@proj.iam.gserviceaccount.com", "project_id": "proj",
        "token_uri": "https://oauth2.example/token", "private_key": _pem(rsa.generate_private_key(65537, 2048)),
    }
    f = tmp_path / "sa.json"
    f.write_text(json.dumps(account))
    monkeypatch.setattr(get_settings(), "fcm_service_account_file", str(f))
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "oauth2.example":
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        body = json.loads(request.content)
        return httpx.Response(404 if body["message"]["token"].startswith("dead") else 200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        assert await native_push.send_fcm("live" * 8, "T", "B", "/notifications#1", client=c) == native_push.OK
        assert await native_push.send_fcm("dead" * 8, "T", "B", "/x", client=c) == native_push.INVALID_TOKEN
    send = [r for r in seen if r.url.host == "fcm.googleapis.com"][0]
    assert send.url.path == "/v1/projects/proj/messages:send"
    assert send.headers["authorization"] == "Bearer at"
    msg = json.loads(send.content)["message"]
    assert msg["notification"] == {"title": "T", "body": "B"} and msg["data"] == {"url": "/notifications#1"}
    assert len([r for r in seen if r.url.host == "oauth2.example"]) == 1  # access token cached


async def test_apns_wire_format_and_dead_token(monkeypatch, tmp_path):
    key = tmp_path / "AuthKey.p8"
    key.write_text(_pem(ec.generate_private_key(ec.SECP256R1())))
    s = get_settings()
    for name, value in (("apns_key_file", str(key)), ("apns_key_id", "KEYID12345"),
                        ("apns_team_id", "TEAMID1234"), ("apns_topic", "com.example.app"),
                        ("apns_use_sandbox", True)):
        monkeypatch.setattr(s, name, value)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("dead" * 16):
            return httpx.Response(410, json={"reason": "Unregistered"})
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        assert await native_push.send_apns("ab" * 32, "T", "B", "/n", client=c) == native_push.OK
        assert await native_push.send_apns("dead" * 16, "T", "B", "/n", client=c) == native_push.INVALID_TOKEN
    r = seen[0]
    assert r.url.host == "api.sandbox.push.apple.com" and r.url.path == f"/3/device/{'ab' * 32}"
    assert r.headers["apns-topic"] == "com.example.app" and r.headers["apns-push-type"] == "alert"
    from jose import jwt
    assert jwt.get_unverified_header(r.headers["authorization"].split()[1])["kid"] == "KEYID12345"
    assert json.loads(r.content)["aps"]["alert"] == {"title": "T", "body": "B"}
    assert len(native_push._apns_cache) == 1  # provider token reused across sends

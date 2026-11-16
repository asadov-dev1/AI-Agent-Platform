import pytest

from tests.platform_helpers import create_project, register_and_login

pytestmark = pytest.mark.asyncio

UID = "device-uid-0123456789abcdef"


def _body(**kw):
    return {"device_uid": UID, "name": "Pixel", "platform": "android", **kw}


async def test_requires_auth(client):
    assert (await client.get("/api/v1/devices")).status_code in (401, 403)
    assert (await client.get("/api/v1/sync/changes")).status_code in (401, 403)


async def test_register_is_idempotent_and_never_returns_token(client):
    h = await register_and_login(client, "dev_user_a")
    r1 = await client.post("/api/v1/devices", json=_body(), headers=h)
    r2 = await client.post(
        "/api/v1/devices",
        json=_body(push_provider="webpush", push_token='{"endpoint":"https://push.example/x","keys":{}}'),
        headers=h,
    )
    assert r1.status_code == r2.status_code == 200
    assert r1.json()["id"] == r2.json()["id"]
    assert "push_token" not in r2.json()
    assert len((await client.get("/api/v1/devices", headers=h)).json()) == 1


async def test_webpush_token_must_be_https_subscription(client):
    h = await register_and_login(client, "dev_user_b")
    r = await client.post(
        "/api/v1/devices", json=_body(push_provider="webpush", push_token="nope"), headers=h
    )
    assert r.status_code == 422


async def test_devices_are_isolated_between_users(client):
    a = await register_and_login(client, "dev_user_c")
    b = await register_and_login(client, "dev_user_d")
    dev = (await client.post("/api/v1/devices", json=_body(), headers=a)).json()
    assert (await client.delete(f"/api/v1/devices/{dev['id']}", headers=b)).status_code == 404
    assert (await client.get("/api/v1/devices", headers=b)).json() == []
    assert (await client.delete(f"/api/v1/devices/{dev['id']}", headers=a)).status_code == 204
    assert (await client.get("/api/v1/devices", headers=a)).json() == []


async def test_sync_changes_scoped_to_owner(client):
    a = await register_and_login(client, "dev_user_e")
    b = await register_and_login(client, "dev_user_f")
    await client.post("/api/v1/conversations", json={"title": "mine"}, headers=a)
    ra = await client.get("/api/v1/sync/changes", headers=a)
    rb = await client.get("/api/v1/sync/changes", headers=b)
    assert ra.status_code == 200
    assert [c["title"] for c in ra.json()["conversations"]] == ["mine"]
    assert rb.json()["conversations"] == []
    later = await client.get(
        "/api/v1/sync/changes", params={"since": ra.json()["server_time"]}, headers=a
    )
    assert later.json()["conversations"] == []

import pytest

from tests.platform_helpers import PASSWORD, register_and_login

pytestmark = pytest.mark.asyncio

DEVICE = {"device_uid": "session-dev-0123456789abcdef", "name": "Pixel", "platform": "android"}


async def _login(client, username, device=True):
    body = {"username": username, "password": PASSWORD}
    if device:
        body["device"] = DEVICE
    r = await client.post("/api/v1/auth/login", json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def _setup(client, username):
    await client.post("/api/v1/auth/register", json={"username": username, "password": PASSWORD})
    return await _login(client, username)


async def test_login_with_device_registers_and_binds_session(client):
    tokens = await _setup(client, "sess_a")
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    devices = (await client.get("/api/v1/devices", headers=h)).json()
    assert [d["device_uid"] for d in devices] == [DEVICE["device_uid"]]
    refreshed = await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 200
    # the rotated pair stays bound to the same device
    h2 = {"Authorization": f"Bearer {refreshed.json()['access_token']}"}
    assert (await client.get("/api/v1/auth/me", headers=h2)).status_code == 200


async def test_revoking_device_ends_refresh_and_access_sessions(client):
    tokens = await _setup(client, "sess_b")
    other = await _login(client, "sess_b", device=False)  # unbound session
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    device_id = (await client.get("/api/v1/devices", headers=h)).json()[0]["id"]
    oh = {"Authorization": f"Bearer {other['access_token']}"}

    assert (await client.delete(f"/api/v1/devices/{device_id}", headers=oh)).status_code == 204

    assert (await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})).status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=h)).status_code == 401  # access token dies too
    # unrelated session on the same account is untouched
    assert (await client.get("/api/v1/auth/me", headers=oh)).status_code == 200
    assert (await client.post("/api/v1/auth/refresh", json={"refresh_token": other["refresh_token"]})).status_code == 200


async def test_revoked_device_can_sign_in_again_with_credentials(client):
    tokens = await _setup(client, "sess_c")
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    device_id = (await client.get("/api/v1/devices", headers=h)).json()[0]["id"]
    oh = {"Authorization": f"Bearer {(await _login(client, 'sess_c', device=False))['access_token']}"}
    await client.delete(f"/api/v1/devices/{device_id}", headers=oh)
    again = await _login(client, "sess_c")
    assert (await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {again['access_token']}"})).status_code == 200


async def test_push_expiry_does_not_end_the_session(client, db_session):
    from app.repositories.device_repository import DeviceRepository

    tokens = await _setup(client, "sess_d")
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    dev = (await client.get("/api/v1/devices", headers=h)).json()[0]
    repo = DeviceRepository(db_session)
    row = await repo.get_active_by_id(dev["id"])
    await repo.clear_push(row)
    assert (await client.get("/api/v1/auth/me", headers=h)).status_code == 200
    assert (await client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})).status_code == 200


async def test_native_token_shapes_are_validated(client):
    h = await register_and_login(client, "sess_e")
    bad = await client.post("/api/v1/devices", json={**DEVICE, "push_provider": "apns", "push_token": "zz"}, headers=h)
    assert bad.status_code == 422
    ok = await client.post("/api/v1/devices", json={**DEVICE, "push_provider": "apns", "push_token": "ab" * 32}, headers=h)
    assert ok.status_code == 200

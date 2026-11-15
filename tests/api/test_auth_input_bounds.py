import pytest

pytestmark = pytest.mark.asyncio


async def test_login_still_works_with_normal_credentials(client):
    await client.post("/api/v1/auth/register", json={"username": "bounds_ok", "password": "hunter22222"})

    resp = await client.post("/api/v1/auth/login", json={"username": "bounds_ok", "password": "hunter22222"})

    assert resp.status_code == 200


@pytest.mark.parametrize(
    "payload",
    [
        {"username": "u" * 65, "password": "hunter22222"},
        {"username": "someone", "password": "p" * 129},
        {"username": "", "password": "hunter22222"},
        {"username": "someone", "password": ""},
    ],
)
async def test_login_rejects_out_of_bounds_credentials_before_touching_the_database(client, payload):
    resp = await client.post("/api/v1/auth/login", json=payload)

    assert resp.status_code == 422


async def test_login_accepts_the_maximum_registerable_lengths(client):
    """The bounds must not lock out any account that registration allows."""
    creds = {"username": "m" * 64, "password": "p" * 128}
    assert (await client.post("/api/v1/auth/register", json=creds)).status_code == 201

    resp = await client.post("/api/v1/auth/login", json=creds)

    assert resp.status_code == 200


@pytest.mark.parametrize("token", ["", "t" * 257])
async def test_refresh_rejects_out_of_bounds_tokens(client, token):
    resp = await client.post("/api/v1/auth/refresh", json={"refresh_token": token})

    assert resp.status_code == 422

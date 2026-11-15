"""Creating conversations is an authenticated write that costs a database row
each time. Registration is open, so without a limit any account can grow the
table without bound. Same limiter (and the same per-user keying) as chat."""
import pytest

from app.core.config import get_settings

pytestmark = pytest.mark.asyncio

CREATE_URL = "/api/v1/conversations"


async def _auth_headers(client, username: str) -> dict:
    await client.post("/api/v1/auth/register", json={"username": username, "password": "hunter22222"})
    login = await client.post("/api/v1/auth/login", json={"username": username, "password": "hunter22222"})
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


async def test_conversation_creation_is_rate_limited(client):
    limit = get_settings().rate_limit_conversation_create_per_minute
    headers = await _auth_headers(client, "convo_flood")

    statuses = [
        (await client.post(CREATE_URL, json={"title": f"t{i}"}, headers=headers)).status_code
        for i in range(limit + 3)
    ]

    assert statuses[:limit] == [201] * limit  # the full allowance works
    assert statuses[limit:] == [429] * 3  # then it is cut off


async def test_the_429_carries_retry_after(client):
    limit = get_settings().rate_limit_conversation_create_per_minute
    headers = await _auth_headers(client, "convo_retry")
    for i in range(limit):
        await client.post(CREATE_URL, json={"title": f"t{i}"}, headers=headers)

    resp = await client.post(CREATE_URL, json={"title": "one too many"}, headers=headers)

    assert resp.status_code == 429
    assert int(resp.headers["Retry-After"]) >= 1


async def test_listing_conversations_is_not_throttled_by_the_creation_limit(client):
    """The limit guards the write, not reads: a client that has used up its
    creation allowance can still list what it has."""
    limit = get_settings().rate_limit_conversation_create_per_minute
    headers = await _auth_headers(client, "convo_reader")
    for i in range(limit + 1):
        await client.post(CREATE_URL, json={"title": f"t{i}"}, headers=headers)

    resp = await client.get(CREATE_URL, headers=headers)

    assert resp.status_code == 200
    assert len(resp.json()) == limit

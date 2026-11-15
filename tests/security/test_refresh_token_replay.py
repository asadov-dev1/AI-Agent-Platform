"""Refresh-token reuse detection must actually hold in production, where
every request has its OWN database session/transaction. Both tests use
independent_session_client for that reason: with the shared-session
`client` fixture an uncommitted change from one request is visible to the
next, which hides exactly the class of bug these tests exist to catch."""
import asyncio

import httpx
import pytest
from sqlalchemy import func, select

from app.database.session import get_session_factory
from app.domain.users.refresh_token_model import RefreshToken
from app.repositories.refresh_token_repository import RefreshTokenRepository

pytestmark = pytest.mark.asyncio

REFRESH_URL = "/api/v1/auth/refresh"


async def _register_and_login(client, username: str) -> dict:
    await client.post("/api/v1/auth/register", json={"username": username, "password": "hunter22222"})
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": "hunter22222"})
    return resp.json()


async def _refresh(client, refresh_token: str) -> httpx.Response:
    return await client.post(REFRESH_URL, json={"refresh_token": refresh_token})


async def test_replaying_a_rotated_token_revokes_the_whole_family_for_real(independent_session_client):
    """A stolen-token replay must kill the legitimate descendant tokens too.
    The revocation has to be COMMITTED even though the replay request itself
    ends in a 401 -- a rolled-back revocation would silently leave the
    attacker (and the user) holding live tokens."""
    client = independent_session_client
    tokens = await _register_and_login(client, "replay_user")

    rotated = await _refresh(client, tokens["refresh_token"])
    assert rotated.status_code == 200
    newest_refresh_token = rotated.json()["refresh_token"]

    replay = await _refresh(client, tokens["refresh_token"])  # the old, already-rotated token
    assert replay.status_code == 401

    # The family is now revoked: even the newest, never-used token must be dead.
    after = await _refresh(client, newest_refresh_token)
    assert after.status_code == 401, "family revocation was rolled back instead of persisted"

    async with get_session_factory()() as session:
        live = await session.scalar(
            select(func.count()).select_from(RefreshToken).where(RefreshToken.revoked_at.is_(None))
        )
    assert live == 0


async def test_concurrent_refresh_of_one_token_issues_exactly_one_new_pair(
    independent_session_client, monkeypatch
):
    """Rotation must be an atomic claim. Forces the exact interleaving behind
    the race -- every request reads the token as 'not yet rotated' before any
    of them records the rotation -- and requires that only one wins."""
    client = independent_session_client
    tokens = await _register_and_login(client, "refresh_race_user")

    concurrency = 4  # below the refresh rate limit (5/min) so a 429 cannot mask the race
    arrived = 0
    all_read = asyncio.Event()
    real_get_by_hash = RefreshTokenRepository.get_by_hash

    async def synchronized(self, token_hash):
        nonlocal arrived
        result = await real_get_by_hash(self, token_hash)
        arrived += 1
        if arrived == concurrency:
            all_read.set()
        await all_read.wait()
        return result

    monkeypatch.setattr(RefreshTokenRepository, "get_by_hash", synchronized)

    results = await asyncio.wait_for(
        asyncio.gather(
            *[_refresh(client, tokens["refresh_token"]) for _ in range(concurrency)],
            return_exceptions=True,
        ),
        timeout=30,
    )

    assert all(isinstance(r, httpx.Response) for r in results), results
    statuses = sorted(r.status_code for r in results)
    assert statuses == [200] + [401] * (concurrency - 1), statuses

    # Exactly one new token was minted: the original + one successor, not one per request.
    async with get_session_factory()() as session:
        total = await session.scalar(select(func.count()).select_from(RefreshToken))
    assert total == 2

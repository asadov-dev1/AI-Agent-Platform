"""Concurrent registration of the same username must yield exactly one
account and controlled 409 conflicts -- never an uncaught IntegrityError
(HTTP 500). Uses independent_session_client so each request really has
its own DB session, which is what makes the race reproducible."""
import asyncio

import httpx
import pytest
from sqlalchemy import func, select

from app.database.session import get_session_factory
from app.domain.users.models import User
from app.repositories.user_repository import UserRepository

pytestmark = pytest.mark.asyncio

CONCURRENCY = 4  # deliberately below the register rate limit (5/min) so 429 can't mask the race
EXPECTED_409 = {"error": "conflict", "message": "Username is already taken"}


@pytest.fixture
def every_request_prechecks_before_any_inserts(monkeypatch):
    """Forces the exact interleaving behind the bug: every concurrent
    request completes its 'is the username free?' check BEFORE any of
    them proceeds to INSERT, so all of them see 'free'. Without this the
    outcome depends on scheduler/connection-pool timing and the test
    would only sometimes exercise the race."""
    arrived = 0
    all_checked = asyncio.Event()
    real_get_by_username = UserRepository.get_by_username

    async def synchronized(self, username):
        nonlocal arrived
        result = await real_get_by_username(self, username)
        arrived += 1
        if arrived == CONCURRENCY:
            all_checked.set()
        await all_checked.wait()
        return result

    monkeypatch.setattr(UserRepository, "get_by_username", synchronized)


async def test_concurrent_registration_of_same_username_creates_one_user_and_controlled_409s(
    independent_session_client, every_request_prechecks_before_any_inserts
):
    payload = {"username": "race_user", "password": "hunter22222"}

    results = await asyncio.wait_for(
        asyncio.gather(
            *[
                independent_session_client.post("/api/v1/auth/register", json=payload)
                for _ in range(CONCURRENCY)
            ],
            return_exceptions=True,
        ),
        timeout=30,
    )

    # An uncaught IntegrityError would surface here as an exception / 500.
    assert all(isinstance(r, httpx.Response) for r in results), results
    statuses = sorted(r.status_code for r in results)
    assert statuses == [201] + [409] * (CONCURRENCY - 1), statuses
    for response in results:
        if response.status_code == 409:
            assert response.json() == EXPECTED_409

    async with get_session_factory()() as session:
        count = await session.scalar(
            select(func.count()).select_from(User).where(User.username == "race_user")
        )
    assert count == 1


async def test_user_can_log_in_after_losing_and_winning_registration_race(independent_session_client):
    """The surviving account must be fully usable (the loser's failed
    INSERT must not have corrupted or half-created anything)."""
    payload = {"username": "race_login_user", "password": "hunter22222"}
    await asyncio.gather(
        *[independent_session_client.post("/api/v1/auth/register", json=payload) for _ in range(CONCURRENCY)],
        return_exceptions=True,
    )

    login = await independent_session_client.post("/api/v1/auth/login", json=payload)

    assert login.status_code == 200
    assert "access_token" in login.json()

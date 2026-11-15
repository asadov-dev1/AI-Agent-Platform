import asyncio

import pytest

pytestmark = pytest.mark.asyncio


async def test_login_rate_limit_blocks_after_threshold(client):
    settings_limit = 5  # matches rate_limit_login_per_minute default
    payload = {"username": "doesnotexist", "password": "wrong"}

    statuses = []
    for _ in range(settings_limit + 2):
        resp = await client.post("/api/v1/auth/login", json=payload)
        statuses.append(resp.status_code)

    # First N are normal auth failures (401), later ones are rate-limited (429).
    assert 429 in statuses
    assert statuses.count(429) >= 1
    assert statuses[0] == 401


async def test_rate_limit_response_includes_retry_after(client):
    payload = {"username": "doesnotexist2", "password": "wrong"}
    resp = None
    for _ in range(10):
        resp = await client.post("/api/v1/auth/login", json=payload)
        if resp.status_code == 429:
            break

    assert resp.status_code == 429
    assert "Retry-After" in resp.headers
    assert int(resp.headers["Retry-After"]) >= 1


async def test_concurrent_requests_cannot_exceed_bucket_capacity():
    """Fires N concurrent calls directly at the rate_limiter dependency
    (bypassing the DB/app layer entirely, since the test client's
    single shared session can't safely serve real concurrent DB
    requests -- that's a test-fixture constraint, not a production
    one) and asserts the number of calls let through never exceeds the
    configured capacity. This proves the Lua EVAL check-and-decrement
    is atomic: no TOCTOU race between concurrent coroutines hitting
    the same Redis-backed bucket."""
    from unittest.mock import MagicMock

    from app.api.dependencies.rate_limit import rate_limiter
    from app.core.exceptions import RateLimitExceededError

    limit = 5
    concurrency = 15
    dependency = rate_limiter("concurrency_test_scope", limit)

    async def call_once():
        request = MagicMock()
        request.client.host = "203.0.113.42"  # fixed IP -> shared bucket
        request.headers = {}
        try:
            await dependency(request)
            return "allowed"
        except RateLimitExceededError:
            return "blocked"

    results = await asyncio.gather(*[call_once() for _ in range(concurrency)])

    allowed = results.count("allowed")
    blocked = results.count("blocked")
    assert allowed <= limit
    assert blocked >= concurrency - limit

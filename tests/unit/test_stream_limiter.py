import asyncio

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.cache import stream_limiter

pytestmark = pytest.mark.asyncio

LIFETIME = 100  # long enough that expiry never interferes unless a test wants it


async def test_allows_up_to_the_cap_then_refuses():
    results = [await stream_limiter.acquire(1, f"s{i}", max_streams=3, slot_lifetime_seconds=LIFETIME) for i in range(5)]

    assert results == [True, True, True, False, False]


async def test_releasing_a_slot_makes_room_again():
    for i in range(2):
        assert await stream_limiter.acquire(1, f"s{i}", 2, LIFETIME)
    assert not await stream_limiter.acquire(1, "s2", 2, LIFETIME)

    await stream_limiter.release(1, "s0")

    assert await stream_limiter.acquire(1, "s3", 2, LIFETIME)


async def test_the_cap_is_per_user():
    assert await stream_limiter.acquire(1, "a", 1, LIFETIME)
    assert not await stream_limiter.acquire(1, "b", 1, LIFETIME)

    assert await stream_limiter.acquire(2, "c", 1, LIFETIME)  # another user is unaffected


async def test_a_leaked_slot_frees_itself_when_it_expires():
    """A crash / killed connection never calls release(); the slot must not
    be held forever."""
    assert await stream_limiter.acquire(1, "leaked", 1, slot_lifetime_seconds=1)
    assert not await stream_limiter.acquire(1, "blocked", 1, LIFETIME)

    await asyncio.sleep(1.3)

    assert await stream_limiter.acquire(1, "after_expiry", 1, LIFETIME)


async def test_concurrent_acquires_cannot_exceed_the_cap():
    results = await asyncio.gather(
        *[stream_limiter.acquire(7, f"s{i}", max_streams=5, slot_lifetime_seconds=LIFETIME) for i in range(40)]
    )

    assert results.count(True) == 5


async def test_releasing_an_unknown_stream_is_harmless():
    await stream_limiter.release(1, "never-acquired")


async def test_fails_open_when_redis_is_unavailable(monkeypatch):
    def _broken():
        raise RedisConnectionError("redis down")

    monkeypatch.setattr(stream_limiter, "get_redis", _broken)

    assert await stream_limiter.acquire(1, "s", 1, LIFETIME) is True
    await stream_limiter.release(1, "s")  # must not raise

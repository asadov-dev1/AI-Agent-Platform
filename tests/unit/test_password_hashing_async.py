"""Argon2 must not run on the event loop. Inline it blocked every other
request in the process for ~190 ms per login/register (measured)."""
import asyncio
import threading
import time

import pytest

from app.core import security
from app.core.config import get_settings
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.services.authentication_service import AuthenticationService

pytestmark = pytest.mark.asyncio

# Inline Argon2 stalls the loop ~180 ms. Offloaded it stalls it single-digit
# ms; the threshold leaves generous headroom for a noisy machine while still
# being far below the broken behavior.
MAX_ALLOWED_STALL_SECONDS = 0.08


class _LoopMonitor:
    """Measures the longest time the event loop was unable to run."""

    def __init__(self):
        self.worst = 0.0
        self._stop = asyncio.Event()
        self._task = None

    async def __aenter__(self):
        async def tick():
            last = time.monotonic()
            while not self._stop.is_set():
                await asyncio.sleep(0.005)
                now = time.monotonic()
                self.worst = max(self.worst, now - last - 0.005)
                last = now

        self._task = asyncio.create_task(tick())
        await asyncio.sleep(0.05)  # let the ticker start
        return self

    async def __aexit__(self, *exc):
        await asyncio.sleep(0.05)
        self._stop.set()
        await self._task


async def test_async_hash_and_verify_round_trip():
    hashed = await security.hash_password_async("correct-horse-battery-staple")

    assert await security.verify_password_async("correct-horse-battery-staple", hashed) is True
    assert await security.verify_password_async("wrong-password", hashed) is False
    assert await security.verify_password_async("anything", "not-a-valid-hash") is False


async def test_hashing_does_not_block_the_event_loop():
    async with _LoopMonitor() as monitor:
        await security.hash_password_async("hunter22222")

    assert monitor.worst < MAX_ALLOWED_STALL_SECONDS, f"event loop stalled {monitor.worst * 1000:.0f} ms"


async def test_verification_does_not_block_the_event_loop():
    hashed = security.hash_password("hunter22222")

    async with _LoopMonitor() as monitor:
        await security.verify_password_async("hunter22222", hashed)

    assert monitor.worst < MAX_ALLOWED_STALL_SECONDS, f"event loop stalled {monitor.worst * 1000:.0f} ms"


async def test_concurrent_hashes_are_capped_to_bound_peak_memory(monkeypatch):
    """Each Argon2 hash needs 64 MiB, so unbounded offloading would trade a
    CPU problem for a memory one. Many concurrent requests must queue."""
    lock = threading.Lock()
    running = peak = 0

    def spy(plain_password: str) -> str:
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.05)
        with lock:
            running -= 1
        return "hash"

    monkeypatch.setattr(security, "hash_password", spy)

    await asyncio.gather(*[security.hash_password_async("pw") for _ in range(16)])

    assert 2 <= peak <= security._PASSWORD_HASH_THREADS


async def test_the_auth_service_actually_uses_the_offloaded_path(db_session):
    """Guards the wiring: a fast helper that the service never calls would
    leave the bug in place."""
    service = AuthenticationService(
        UserRepository(db_session), RefreshTokenRepository(db_session), get_settings()
    )

    async with _LoopMonitor() as monitor:
        await service.register("async_hash_user", "hunter22222")
        await db_session.commit()
        await service.login("async_hash_user", "hunter22222")

    assert monitor.worst < MAX_ALLOWED_STALL_SECONDS, f"event loop stalled {monitor.worst * 1000:.0f} ms"

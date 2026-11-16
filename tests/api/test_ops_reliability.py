"""Phase 15: readiness, draining, dependency-failure mapping."""
import asyncio

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeout

from app.api.routes import health
from app.core import lifecycle
from app.database.session import get_db_session
from app.main import app


@pytest.fixture(autouse=True)
def _reset():
    lifecycle.reset_for_tests()
    yield
    lifecycle.reset_for_tests()
    app.dependency_overrides.pop(get_db_session, None)


async def test_ready_ok_and_liveness_independent_of_dependencies(client):
    ready = await client.get("/ready")
    assert ready.status_code == 200 and ready.json()["checks"] == {"database": "ok", "redis": "ok", "broker": "ok"}
    assert (await client.get("/health")).json() == {"status": "ok"}


async def test_ready_fails_while_draining_but_liveness_stays_up(client):
    lifecycle.begin_draining()
    drained = await client.get("/ready")
    assert drained.status_code == 503 and drained.json()["checks"]["lifecycle"] == "draining"
    assert drained.headers["Retry-After"] == "5"
    assert (await client.get("/health")).status_code == 200  # never restart a draining-but-alive process


async def test_ready_degrades_without_leaking_error_text(client, monkeypatch):
    class Dead:
        async def ping(self):
            raise RedisConnectionError("connect to redis://user:secret@internal-host:6379 failed")

    monkeypatch.setattr(health, "get_redis", lambda: Dead())
    response = await client.get("/ready")
    assert response.status_code == 503
    body = response.text
    assert response.json()["checks"]["redis"] == "error" and "secret" not in body and "internal-host" not in body


async def test_hung_dependency_times_out_instead_of_hanging_the_probe(client, monkeypatch):
    class Hung:
        async def ping(self):
            await asyncio.sleep(30)

    monkeypatch.setattr(health, "get_redis", lambda: Hung())
    monkeypatch.setattr(health, "CHECK_TIMEOUT_SECONDS", 0.05)
    response = await asyncio.wait_for(client.get("/ready"), 5)
    assert response.status_code == 503 and response.json()["checks"]["redis"] == "error"


@pytest.mark.parametrize("error", [
    OperationalError("SELECT 1", {}, Exception("connection refused")),
    PoolTimeout("QueuePool limit of size 10 overflow 10 reached"),
])
async def test_database_outage_is_503_with_retry_after_not_500(client, error):
    async def broken():
        raise error
        yield  # pragma: no cover

    app.dependency_overrides[get_db_session] = broken
    response = await client.get("/api/v1/conversations", headers={"Authorization": "Bearer x"})
    # (the auth dependency needs a session too, so the outage surfaces first)
    assert response.status_code == 503 and response.json()["error"] == "database_unavailable"
    assert response.headers["Retry-After"] == "5" and "connection refused" not in response.text

"""Health endpoints.

* ``GET /health``  liveness: the process is up and its event loop answers. No
  dependency checks -- a database outage must not make the orchestrator
  restart healthy API processes.
* ``GET /ready``   readiness: this instance can serve traffic NOW. Checks
  PostgreSQL and Redis (each bounded by a short timeout so a hung dependency
  yields 503 quickly instead of hanging the probe) and the Celery broker, and
  fails while the process is draining for shutdown. Load balancers should
  route on this one. The body reports per-dependency status only -- no
  hostnames, versions or error text.
"""
import asyncio

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.redis_client import get_redis
from app.core.config import Settings, get_settings
from app.core.lifecycle import is_draining
from app.core.logging import get_logger
from app.database.session import get_db_session

router = APIRouter(tags=["health"])
logger = get_logger(__name__)
CHECK_TIMEOUT_SECONDS = 2.0


@router.get("/health")
async def liveness() -> dict:
    """Liveness: process is up. No dependency checks -- must be cheap."""
    return {"status": "ok"}


async def _check(name: str, coro) -> str:
    try:
        await asyncio.wait_for(coro, CHECK_TIMEOUT_SECONDS)
        return "ok"
    except Exception as exc:  # any failure/timeout => not ready; never leak the text
        logger.warning("readiness_check_failed", extra={"dependency": name, "error_type": type(exc).__name__})
        return "error"


async def _ping_broker(settings: Settings) -> None:
    broker = Redis.from_url(settings.celery_broker_url, socket_timeout=CHECK_TIMEOUT_SECONDS,
                            socket_connect_timeout=CHECK_TIMEOUT_SECONDS)
    try:
        await broker.ping()
    finally:
        await broker.aclose()


@router.get("/ready")
async def readiness(session: AsyncSession = Depends(get_db_session),
                    settings: Settings = Depends(get_settings)) -> JSONResponse:
    """Readiness: dependencies (DB, Redis, broker) reachable and not draining."""
    checks = {
        "database": await _check("database", session.execute(text("SELECT 1"))),
        "redis": await _check("redis", get_redis().ping()),
        "broker": await _check("broker", _ping_broker(settings)),
    }
    if is_draining():
        checks["lifecycle"] = "draining"
    overall_ok = all(v == "ok" for k, v in checks.items())
    return JSONResponse(
        status_code=200 if overall_ok else 503,
        headers={} if overall_ok else {"Retry-After": "5"},
        content={"status": "ok" if overall_ok else "degraded", "checks": checks},
    )

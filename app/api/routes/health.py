from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.redis_client import get_redis
from app.database.session import get_db_session

router = APIRouter(tags=["health"])


@router.get("/health")
async def liveness() -> dict:
    """Liveness: process is up. No dependency checks -- must be cheap."""
    return {"status": "ok"}


@router.get("/ready")
async def readiness(session: AsyncSession = Depends(get_db_session)) -> JSONResponse:
    """Readiness: dependencies (DB, Redis) are actually reachable."""
    checks = {"database": "unknown", "redis": "unknown"}

    try:
        await session.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        checks["database"] = "error"

    try:
        redis = get_redis()
        await redis.ping()
        checks["redis"] = "ok"
    except Exception:
        checks["redis"] = "error"

    overall_ok = all(v == "ok" for v in checks.values())
    return JSONResponse(
        status_code=200 if overall_ok else 503,
        content={"status": "ok" if overall_ok else "degraded", "checks": checks},
    )

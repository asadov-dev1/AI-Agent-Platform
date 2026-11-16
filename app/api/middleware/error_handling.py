from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import InterfaceError as SQLAlchemyInterfaceError
from sqlalchemy.exc import OperationalError as SQLAlchemyOperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.core.metrics import DB_POOL_WAIT_TIMEOUTS

logger = get_logger(__name__)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        logger.warning(
            "app_error",
            extra={"error_code": exc.error_code, "path": request.url.path},
        )
        headers = {}
        retry_after = getattr(exc, "retry_after_seconds", None)
        if retry_after is not None:
            headers["Retry-After"] = str(max(1, int(retry_after) + 1))
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.error_code, "message": exc.message},
            headers=headers,
        )

    # Dependency outages are 503 + Retry-After (a client/LB should retry or fail
    # over), not a 500 that looks like an application bug. Pool exhaustion
    # (sqlalchemy TimeoutError) is the overload signal: shed load, don't hang.
    @app.exception_handler(SQLAlchemyOperationalError)
    @app.exception_handler(SQLAlchemyInterfaceError)
    @app.exception_handler(SQLAlchemyTimeoutError)
    async def handle_database_unavailable(request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, SQLAlchemyTimeoutError):
            DB_POOL_WAIT_TIMEOUTS.inc()
        logger.error("database_unavailable", extra={"path": request.url.path, "error_type": type(exc).__name__})
        return JSONResponse(
            status_code=503, headers={"Retry-After": "5"},
            content={"error": "database_unavailable", "message": "The service is temporarily unavailable. Please retry shortly."},
        )

    @app.exception_handler(RedisConnectionError)
    @app.exception_handler(RedisTimeoutError)
    async def handle_redis_unavailable(request: Request, exc: Exception) -> JSONResponse:
        logger.error("redis_unavailable", extra={"path": request.url.path, "error_type": type(exc).__name__})
        return JSONResponse(
            status_code=503, headers={"Retry-After": "5"},
            content={"error": "dependency_unavailable", "message": "The service is temporarily unavailable. Please retry shortly."},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        # Never leak internal details -- log full detail server-side only.
        logger.error("unhandled_exception", exc_info=True, extra={"path": request.url.path})
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "message": "An unexpected error occurred"},
        )

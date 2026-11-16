"""Periodic operations work (runs on the control queue):

* ``evaluate_alerts``: one alert evaluation pass (app/services/alerting_service.py).
* ``seal_audit_log``: folds new audit rows into a tamper-evidence seal.

Worker task bodies run in their own event loop (async_bridge.run_async), so
Redis clients are created per run and closed -- a client from the API's
process-wide pool is bound to another loop.
"""
from redis.asyncio import Redis

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.services.alerting_service import AlertingService
from app.services.audit_integrity_service import AuditIntegrityService

logger = get_logger(__name__)


async def evaluate_alerts() -> dict:
    settings = get_settings()
    redis = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=3, socket_connect_timeout=3)
    broker = Redis.from_url(settings.celery_broker_url, socket_timeout=3, socket_connect_timeout=3)
    try:
        async with new_worker_session_context() as session:
            result = await AlertingService(session, settings).evaluate(redis, broker)
            await session.commit()
    finally:
        await redis.aclose()
        await broker.aclose()
    if result["opened"] or result["resolved"]:
        logger.info("alert_evaluation", extra=result)
    return result


async def seal_audit_log() -> int:
    settings = get_settings()
    async with new_worker_session_context() as session:
        sealed = await AuditIntegrityService(session, settings).seal_pending()
        await session.commit()
    return sealed

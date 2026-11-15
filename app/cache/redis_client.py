from redis.asyncio import ConnectionPool, Redis

from app.core.config import Settings, get_settings

_pool: ConnectionPool | None = None


def get_redis(settings: Settings | None = None) -> Redis:
    """Returns a Redis client backed by a process-wide connection pool."""
    global _pool
    settings = settings or get_settings()
    if _pool is None:
        _pool = ConnectionPool.from_url(settings.redis_url, decode_responses=True)
    return Redis(connection_pool=_pool)

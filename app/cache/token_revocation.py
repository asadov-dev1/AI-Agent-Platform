from datetime import datetime, timezone

from app.cache.redis_client import get_redis

_REVOKED_KEY_PREFIX = "revoked_token:"


async def revoke(jti: str, expires_at: datetime) -> None:
    """Blacklists a token's jti until its own natural expiry (Sec. 12:
    logout / token revocation).

    TTL is set to the token's remaining lifetime, not a fixed value:
    once the token would have expired anyway, the blacklist entry is
    no longer needed and Redis reclaims it automatically -- no
    unbounded growth, no separate cleanup job required.
    """
    ttl_seconds = max(1, int((expires_at - datetime.now(timezone.utc)).total_seconds()))
    redis = get_redis()
    await redis.set(f"{_REVOKED_KEY_PREFIX}{jti}", "1", ex=ttl_seconds)


async def is_revoked(jti: str) -> bool:
    redis = get_redis()
    return await redis.exists(f"{_REVOKED_KEY_PREFIX}{jti}") == 1

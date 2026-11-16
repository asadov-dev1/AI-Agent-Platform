from datetime import datetime, timezone

from app.cache.redis_client import get_redis

_REVOKED_KEY_PREFIX = "revoked_token:"
_REVOKED_SESSION_PREFIX = "revoked_session:"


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


async def revoke_sessions(session_ids: list[str], ttl_seconds: int) -> None:
    """Marks session (refresh-token family) ids revoked so every access token
    carrying that ``sid`` stops working at once. The TTL only has to outlive
    the longest access token (``jwt_expire_minutes``); the durable truth stays
    on the refresh_tokens rows, Redis just makes the cut-off immediate."""
    if not session_ids:
        return
    redis = get_redis()
    async with redis.pipeline() as pipe:
        for sid in session_ids:
            pipe.set(f"{_REVOKED_SESSION_PREFIX}{sid}", "1", ex=max(1, ttl_seconds))
        await pipe.execute()


async def is_session_revoked(session_id: str) -> bool:
    return await get_redis().exists(f"{_REVOKED_SESSION_PREFIX}{session_id}") == 1

"""Per-key request counters for the developer portal.

EPHEMERAL by design: Redis holds daily counters (35-day TTL) used only
for usage visibility. They are not billing or audit data -- the durable
record of key lifecycle and denials is the audit log, and durable
consumption (tokens, cost) is the per-user usage ledger. Losing these
counters loses a chart, never correctness. Redis errors are swallowed.
"""
from datetime import datetime, timedelta, timezone

from redis.exceptions import RedisError

from app.cache.redis_client import get_redis
from app.core.logging import get_logger

logger = get_logger(__name__)

_TTL_SECONDS = 35 * 24 * 3600
OUTCOMES = ("requests", "denied", "rate_limited")


def _day(dt: datetime) -> str:
    return dt.strftime("%Y%m%d")


def _key(key_id: int, day: str) -> str:
    return f"apikey:usage:{key_id}:{day}"


async def record(key_id: int, outcome: str = "requests") -> None:
    if outcome not in OUTCOMES:
        return
    try:
        redis = get_redis()
        key = _key(key_id, _day(datetime.now(timezone.utc)))
        pipe = redis.pipeline()
        pipe.hincrby(key, outcome, 1)
        pipe.expire(key, _TTL_SECONDS)
        await pipe.execute()
    except RedisError:
        logger.warning("api_key_usage_redis_unavailable")


async def should_touch(key_id: int) -> bool:
    """True at most once a minute per key (gate for the last_used write)."""
    try:
        return bool(await get_redis().set(f"apikey:touch:{key_id}", "1", nx=True, ex=60))
    except RedisError:
        return False


async def daily_usage(key_id: int, days: int = 14) -> list[dict]:
    today = datetime.now(timezone.utc)
    out: list[dict] = []
    try:
        redis = get_redis()
        for offset in range(days - 1, -1, -1):
            d = today - timedelta(days=offset)
            raw = await redis.hgetall(_key(key_id, _day(d)))
            out.append(
                {"date": d.strftime("%Y-%m-%d")}
                | {o: int(raw.get(o, 0)) for o in OUTCOMES}
            )
    except RedisError:
        logger.warning("api_key_usage_redis_unavailable")
        return []
    return out

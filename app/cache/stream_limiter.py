"""Per-user cap on concurrently open SSE streams.

Each open stream polls the database twice a second for up to
MAX_STREAM_SECONDS, so an unbounded number of streams per user is an
easy way for one authenticated client to generate sustained database
load. The token-bucket rate limiter bounds request *rate*, not how many
long-lived connections stay open, hence this separate control.

State is a Redis sorted set per user: member = stream id, score = the
moment that stream's slot expires. Expired members are purged on every
acquire, so a slot leaked by a crashed process, a killed connection, or
a stream that never started frees itself without any cleanup job. The
purge + count + insert runs as one Lua script, so concurrent requests
cannot both slip under the cap.

Redis unavailable -> fail open (log and allow), matching the platform's
documented policy for the rate limiter: a Redis blip must not take down
streaming for everyone.
"""
import time

from redis.exceptions import RedisError

from app.cache.redis_client import get_redis
from app.core.logging import get_logger

logger = get_logger(__name__)

_KEY_PREFIX = "sse_streams:user:"

# KEYS[1] = zset key; ARGV = now, slot lifetime (s), max streams, stream id
_ACQUIRE_LUA = """
redis.call("ZREMRANGEBYSCORE", KEYS[1], "-inf", ARGV[1])
if redis.call("ZCARD", KEYS[1]) >= tonumber(ARGV[3]) then
    return 0
end
redis.call("ZADD", KEYS[1], tonumber(ARGV[1]) + tonumber(ARGV[2]), ARGV[4])
redis.call("EXPIRE", KEYS[1], math.ceil(tonumber(ARGV[2])) + 5)
return 1
"""


async def acquire(user_id: int, stream_id: str, max_streams: int, slot_lifetime_seconds: float) -> bool:
    """Claims a stream slot for the user. False means the cap is reached.

    slot_lifetime_seconds must be at least as long as the stream itself;
    it is only the safety net for slots that are never explicitly released.
    """
    try:
        result = await get_redis().eval(
            _ACQUIRE_LUA,
            1,
            f"{_KEY_PREFIX}{user_id}",
            time.time(),
            slot_lifetime_seconds,
            max_streams,
            stream_id,
        )
    except RedisError:
        logger.warning("stream_limiter_redis_unavailable")
        return True  # fail open
    return int(result) == 1


async def release(user_id: int, stream_id: str) -> None:
    try:
        await get_redis().zrem(f"{_KEY_PREFIX}{user_id}", stream_id)
    except RedisError:
        logger.warning("stream_limiter_redis_unavailable")  # the slot expires on its own

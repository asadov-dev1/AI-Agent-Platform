"""Distributed, Redis-backed rate limiting: atomic token bucket.

Why token bucket over fixed-window: a fixed-window counter allows a
burst of up to 2x the limit at the window boundary (N requests at
23:00:59 + N more at 23:01:00). For an endpoint that triggers a paid,
expensive LLM call, that boundary burst is a real cost/abuse concern,
not just a theoretical fairness issue. Token bucket smooths this out:
tokens refill continuously at a fixed rate, so the maximum burst is
bounded by the bucket capacity regardless of when in time it happens.

Atomicity: the check-and-decrement must be a single atomic operation
or two concurrent requests can both read "1 token left" and both
proceed. This is implemented as a Lua script (EVAL), which Redis runs
atomically -- no separate GET+SET race window.

Limits are applied per-user (when authenticated) AND per-IP (always),
so a single compromised/shared IP can't exhaust one user's budget and
vice versa; both checks must pass.

Redis-down behavior: fails OPEN (allows the request) but logs a
warning. Rationale: rate limiting is an abuse-prevention control, not
a correctness control -- taking down the entire API because Redis is
briefly unavailable would be a worse outcome than temporarily
unmetered traffic. This is a deliberate, documented trade-off.
"""
from fastapi import Request
from redis.exceptions import RedisError

from app.cache.redis_client import get_redis
from app.core.config import get_settings
from app.core.exceptions import AuthenticationError, RateLimitExceededError
from app.core.logging import get_logger
from app.core.security import decode_access_token

logger = get_logger(__name__)

# KEYS[1] = bucket key, ARGV[1] = capacity, ARGV[2] = refill_per_second,
# ARGV[3] = now (float seconds), ARGV[4] = ttl_seconds
# Returns {allowed (0/1), tokens_remaining, seconds_until_next_token}
_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_per_second = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])

local bucket = redis.call("HMGET", key, "tokens", "updated_at")
local tokens = tonumber(bucket[1])
local updated_at = tonumber(bucket[2])

if tokens == nil then
    tokens = capacity
    updated_at = now
end

local elapsed = math.max(0, now - updated_at)
tokens = math.min(capacity, tokens + elapsed * refill_per_second)

local allowed = 0
if tokens >= 1 then
    allowed = 1
    tokens = tokens - 1
end

redis.call("HMSET", key, "tokens", tokens, "updated_at", now)
redis.call("EXPIRE", key, ttl)

local seconds_until_next_token = 0
if tokens < 1 then
    seconds_until_next_token = (1 - tokens) / refill_per_second
end

return {allowed, tostring(tokens), tostring(seconds_until_next_token)}
"""


async def _check_bucket(redis, key: str, capacity: int, refill_per_second: float) -> tuple[bool, float]:
    import time

    now = time.time()
    ttl = max(60, int(capacity / refill_per_second) + 60)
    result = await redis.eval(
        _TOKEN_BUCKET_LUA, 1, key, capacity, refill_per_second, now, ttl
    )
    allowed = bool(int(result[0]))
    retry_after = float(result[2])
    return allowed, retry_after


async def check_named_bucket(name: str, limit_per_minute: int) -> tuple[bool, float]:
    """One token bucket (capacity = limit, refilling to full each minute)
    under ``ratelimit:tb:<name>``. Returns (allowed, retry_after_seconds).
    Fails open on Redis errors, like ``rate_limiter``."""
    try:
        return await _check_bucket(
            get_redis(), f"ratelimit:tb:{name}", limit_per_minute, limit_per_minute / 60.0
        )
    except RedisError:
        logger.warning("rate_limiter_redis_unavailable", extra={"scope": name})
        return True, 0.0


# Real access tokens are a few hundred bytes. Anything far larger is not worth
# decoding just to pick a rate-limit bucket.
_MAX_BEARER_TOKEN_CHARS = 4096


def _authenticated_user_id(request: Request) -> int | None:
    """The user id proven by a validly SIGNED bearer token, else None.

    The per-user bucket must be keyed on identity. Keying it on a slice of
    the raw token (as this module once did) is wrong twice over: a JWT's
    leading bytes are the constant header plus the first characters of the
    payload, so unrelated users collided into one shared bucket (one user's
    burst throttled others); and a per-token key lets a user mint a new
    token (log in again) to escape their own limit.

    Only the signature/expiry are verified here (no revocation or DB check
    -- that is get_current_user's job). A forged or garbage token yields None
    and the request is still limited by its per-IP bucket, so an attacker
    cannot create arbitrary per-user buckets.
    """
    auth_header = request.headers.get("authorization", "")
    if not auth_header.lower().startswith("bearer "):
        return None
    token = auth_header[7:].strip()
    if not token or len(token) > _MAX_BEARER_TOKEN_CHARS:
        return None
    try:
        return decode_access_token(token, get_settings()).user_id
    except AuthenticationError:
        return None


def rate_limiter(scope: str, limit_per_minute: int):
    """Returns a FastAPI dependency enforcing a token bucket sized so
    its capacity equals limit_per_minute and it refills to full every
    minute -- i.e. the steady-state throughput matches the documented
    "N per minute" limit, but bursts are smoothed rather than allowed
    to double at window edges.

    Applies BOTH a per-IP bucket (always) and a per-user bucket (only
    when the request is authenticated) -- both must have capacity.
    """
    refill_per_second = limit_per_minute / 60.0

    async def dependency(request: Request) -> None:
        client_ip = request.client.host if request.client else "unknown"

        try:
            redis = get_redis()

            ip_key = f"ratelimit:tb:{scope}:ip:{client_ip}"
            allowed, retry_after = await _check_bucket(
                redis, ip_key, limit_per_minute, refill_per_second
            )
            if not allowed:
                raise RateLimitExceededError(
                    f"Rate limit exceeded for {scope}. Try again shortly.",
                    retry_after_seconds=retry_after,
                )

            # Per-user bucket, only for a validly signed token, so
            # authenticated abuse can't hide behind IP rotation.
            user_id = _authenticated_user_id(request)
            if user_id is not None:
                user_key = f"ratelimit:tb:{scope}:user:{user_id}"
                allowed, retry_after = await _check_bucket(
                    redis, user_key, limit_per_minute, refill_per_second
                )
                if not allowed:
                    raise RateLimitExceededError(
                        f"Rate limit exceeded for {scope}. Try again shortly.",
                        retry_after_seconds=retry_after,
                    )
        except RedisError:
            logger.warning("rate_limiter_redis_unavailable", extra={"scope": scope})
            return  # fail open -- see module docstring

    return dependency

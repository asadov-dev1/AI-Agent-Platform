"""The per-user rate-limit bucket must be keyed on the authenticated user,
not on an arbitrary slice of the bearer string. Calls the dependency
directly (as test_rate_limiting.py does for concurrency) with a distinct
client IP per call so the per-IP bucket can never be what blocks a request."""
import pytest
from starlette.requests import Request

from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import RateLimitExceededError
from app.core.security import create_access_token

pytestmark = pytest.mark.asyncio

LIMIT = 3
_ip_counter = 0


def _request(authorization: str | None) -> Request:
    global _ip_counter
    _ip_counter += 1
    headers = [(b"authorization", authorization.encode())] if authorization else []
    scope = {"type": "http", "headers": headers, "client": (f"10.9.{_ip_counter // 250}.{_ip_counter % 250}", 5000)}
    return Request(scope)


def _bearer(user_id: int) -> str:
    return f"Bearer {create_access_token(user_id, get_settings())}"


async def _exhaust(dependency, user_id: int) -> None:
    for _ in range(LIMIT):
        await dependency(_request(_bearer(user_id)))
    with pytest.raises(RateLimitExceededError):
        await dependency(_request(_bearer(user_id)))


async def test_one_users_burst_does_not_throttle_a_different_user():
    """Users 1000 and 1001 produce tokens whose first 50 characters are
    identical, so a bucket keyed on that prefix would be shared between
    them: one user could exhaust everyone's limit."""
    assert _bearer(1000)[7:57] == _bearer(1001)[7:57], "premise: these tokens share a 50-char prefix"
    dependency = rate_limiter("isolation_test", LIMIT)

    await _exhaust(dependency, user_id=1000)

    await dependency(_request(_bearer(1001)))  # must NOT raise


async def test_a_user_cannot_escape_their_limit_by_minting_a_new_token():
    """Every login mints a fresh token (new jti). The limit has to follow the
    user, otherwise it is trivially bypassed by logging in again."""
    dependency = rate_limiter("rotation_test", LIMIT)

    await _exhaust(dependency, user_id=2000)

    with pytest.raises(RateLimitExceededError):
        await dependency(_request(_bearer(2000)))  # brand-new token, same user


async def test_an_invalid_bearer_token_is_still_ip_limited_and_never_crashes():
    dependency = rate_limiter("invalid_token_test", LIMIT)

    # No per-user bucket can be derived from garbage, so the request simply
    # falls through to the per-IP bucket (and, later, to authentication,
    # which rejects it) -- it must not raise anything here.
    await dependency(_request("Bearer not-a-real-token"))

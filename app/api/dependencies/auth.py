from datetime import datetime, timezone

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import api_key_usage, token_revocation
from app.core.api_keys import hash_api_key, looks_like_api_key
from app.core.api_scopes import required_scope
from app.core.config import Settings, get_settings
from app.core.exceptions import AuthenticationError, AuthorizationError, RateLimitExceededError
from app.core.security import decode_access_token
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.api_key_repository import ApiKeyRepository
from app.repositories.device_repository import DeviceRepository
from app.repositories.user_repository import UserRepository

_bearer = HTTPBearer()


async def _authenticate_api_key(
    raw_key: str, request: Request, session: AsyncSession
) -> User:
    """Resolves an ``aap_`` API key to its owner, enforcing revocation,
    expiry, the endpoint allowlist, the key's scopes and its rate limit.

    Denials are audited and committed before raising (as for permission
    denials) so probing with a key leaves a trace. The key is attached to
    ``request.state.api_key`` for downstream code."""
    from app.api.dependencies.rate_limit import check_named_bucket
    from app.services.audit_service import DENIED, AuditService

    key = await ApiKeyRepository(session).get_by_hash(hash_api_key(raw_key))
    now = datetime.now(timezone.utc)
    if key is None or key.revoked_at is not None or (
        key.expires_at is not None and key.expires_at <= now
    ):
        raise AuthenticationError("Invalid, expired or revoked API key")

    user = await UserRepository(session).get_by_id(key.user_id)
    if user is None or not user.is_active:
        raise AuthenticationError("Account is inactive or does not exist")

    need = required_scope(request.method, request.url.path)
    reason = None
    if need is None:
        reason = "API keys cannot call this endpoint"
    elif need and need not in (key.scopes or []):
        reason = f"This API key lacks the required scope: {need}"
    if reason is not None:
        await api_key_usage.record(key.id, "denied")
        await AuditService(session).record(
            "api_key.denied", actor_user_id=user.id, outcome=DENIED,
            resource_type="api_key", resource_id=key.id,
            details={"path": request.url.path, "method": request.method, "required_scope": need},
            request=request,
        )
        await session.commit()
        raise AuthorizationError(reason)

    allowed, retry_after = await check_named_bucket(
        f"apikey:{key.id}", key.rate_limit_per_minute
    )
    if not allowed:
        await api_key_usage.record(key.id, "rate_limited")
        raise RateLimitExceededError(
            "API key rate limit exceeded. Try again shortly.", retry_after_seconds=retry_after
        )

    # Plan limit on monthly API requests, then durable metering. Committed
    # here (as the denial paths above do) so a read-only request still records
    # it. No plan limit => no gate.
    from app.services.usage_meter_service import UsageMeterService

    meter = UsageMeterService(session)
    await meter.ensure_available(user.id, "api_requests")
    await meter.ensure_user_orgs_available(user.id, "api_requests")
    await meter.record_api_request(user.id, key.id)
    await session.commit()
    await api_key_usage.record(key.id, "requests")
    if await api_key_usage.should_touch(key.id):
        from app.database.session import get_session_factory

        async with get_session_factory()() as touch_session:
            await ApiKeyRepository(touch_session).touch(
                key.id, request.client.host[:64] if request.client else None
            )
            await touch_session.commit()

    request.state.api_key = key
    return user


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
) -> User:
    """Decodes the JWT, verifies it hasn't been revoked (logout), and
    verifies the user still exists and is active.

    This closes two audit findings: a token alone was previously
    trusted with no active-user check, and there was no way to
    invalidate a token before its natural expiry (no logout).
    """
    if looks_like_api_key(credentials.credentials):
        return await _authenticate_api_key(credentials.credentials, request, session)

    decoded = decode_access_token(credentials.credentials, settings)

    if await token_revocation.is_revoked(decoded.jti):
        raise AuthenticationError("Token has been revoked")

    if decoded.session_id is not None and await token_revocation.is_session_revoked(decoded.session_id):
        raise AuthenticationError("This session has been revoked")

    if decoded.device_id is not None and await DeviceRepository(session).get_active_by_id(
        decoded.device_id
    ) is None:
        # The device was revoked: its access tokens stop working at once,
        # not at their natural expiry.
        raise AuthenticationError("This device has been revoked")

    user = await UserRepository(session).get_by_id(decoded.user_id)
    if user is None or not user.is_active:
        raise AuthenticationError("Account is inactive or does not exist")

    if user.must_change_password and request.url.path not in _PASSWORD_CHANGE_ALLOWED_PATHS:
        from app.core.exceptions import PasswordChangeRequiredError

        raise PasswordChangeRequiredError("You must change your password before continuing")

    return user


# The only calls an account flagged ``must_change_password`` may make.
_PASSWORD_CHANGE_ALLOWED_PATHS = frozenset({
    "/api/v1/auth/me",
    "/api/v1/auth/logout",
    "/api/v1/auth/password",
})


def require_permission(permission):
    """Dependency factory: the current user must hold ``permission``
    (app/core/permissions.py). The role is read from the database row
    loaded by get_current_user, so a demotion applies to the very next
    request.

    A denial is written to the audit log and committed before the 403 is
    raised -- otherwise the failed request would roll the entry back and
    probing for admin endpoints would leave no trace.
    """
    from fastapi import Request

    from app.core.exceptions import AuthorizationError
    from app.core.permissions import role_has_permission
    from app.services.audit_service import DENIED, AuditService

    async def dependency(
        request: Request,
        current_user: User = Depends(get_current_user),
        session: AsyncSession = Depends(get_db_session),
    ) -> User:
        if role_has_permission(current_user.role, permission) and getattr(
            request.state, "api_key", None
        ) is None:  # an API key never carries platform permissions
            return current_user
        await AuditService(session).record(
            "permission.denied",
            actor_user_id=current_user.id,
            outcome=DENIED,
            details={"permission": permission.value, "path": request.url.path},
            request=request,
        )
        await session.commit()
        raise AuthorizationError("You do not have permission to perform this action")

    return dependency

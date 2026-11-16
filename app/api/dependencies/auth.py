from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import token_revocation
from app.core.config import Settings, get_settings
from app.core.exceptions import AuthenticationError
from app.core.security import decode_access_token
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.device_repository import DeviceRepository
from app.repositories.user_repository import UserRepository

_bearer = HTTPBearer()


async def get_current_user(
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
    decoded = decode_access_token(credentials.credentials, settings)

    if await token_revocation.is_revoked(decoded.jti):
        raise AuthenticationError("Token has been revoked")

    if decoded.device_id is not None and await DeviceRepository(session).get_active_by_id(
        decoded.device_id
    ) is None:
        # The device was revoked: its access tokens stop working at once,
        # not at their natural expiry.
        raise AuthenticationError("This device has been revoked")

    user = await UserRepository(session).get_by_id(decoded.user_id)
    if user is None or not user.is_active:
        raise AuthenticationError("Account is inactive or does not exist")

    return user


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
        if role_has_permission(current_user.role, permission):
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

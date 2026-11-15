from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import token_revocation
from app.core.config import Settings, get_settings
from app.core.exceptions import AuthenticationError
from app.core.security import decode_access_token
from app.database.session import get_db_session
from app.domain.users.models import User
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

    user = await UserRepository(session).get_by_id(decoded.user_id)
    if user is None or not user.is_active:
        raise AuthenticationError("Account is inactive or does not exist")

    return user

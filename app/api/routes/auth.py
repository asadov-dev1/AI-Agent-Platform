from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.rate_limit import rate_limiter
from app.cache import token_revocation
from app.core.config import Settings, get_settings
from app.core.exceptions import TokenReuseDetectedError
from app.core.security import decode_access_token
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import LoginRequest, RefreshRequest, RegisterRequest, TokenResponse
from app.services.authentication_service import AuthenticationService

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

_settings = get_settings()
_bearer = HTTPBearer()


def _service(session: AsyncSession, settings: Settings) -> AuthenticationService:
    return AuthenticationService(
        UserRepository(session), RefreshTokenRepository(session), settings
    )


@router.post("/register", status_code=201)
async def register(
    payload: RegisterRequest,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    _rate_limit: None = Depends(rate_limiter("register", _settings.rate_limit_login_per_minute)),
) -> dict:
    service = _service(session, settings)
    user_id = await service.register(payload.username, payload.password)
    await session.commit()
    return {"user_id": user_id, "username": payload.username}


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    _rate_limit: None = Depends(rate_limiter("login", _settings.rate_limit_login_per_minute)),
) -> TokenResponse:
    service = _service(session, settings)
    access_token, refresh_token = await service.login(payload.username, payload.password)
    await session.commit()
    return TokenResponse(access_token=access_token, refresh_token=refresh_token)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    payload: RefreshRequest,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    _rate_limit: None = Depends(rate_limiter("refresh", _settings.rate_limit_login_per_minute)),
) -> TokenResponse:
    """Rotates a refresh token for a new access + refresh token pair
    (Sec. 12). Rate-limited like login/register -- a refresh endpoint
    is just as valuable a brute-force target."""
    service = _service(session, settings)
    try:
        access_token, new_refresh_token = await service.refresh(payload.refresh_token)
    except TokenReuseDetectedError:
        # The service has just revoked the whole token family. Without this
        # commit the session is discarded with the failed request and the
        # revocation is rolled back -- detection would work only on paper.
        await session.commit()
        raise
    await session.commit()
    return TokenResponse(access_token=access_token, refresh_token=new_refresh_token)


@router.post("/logout", status_code=204)
async def logout(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
    settings: Settings = Depends(get_settings),
    current_user: User = Depends(get_current_user),
) -> None:
    """Revokes the presented token immediately (Sec. 12: logout,
    token revocation) -- it stops working right away rather than
    remaining valid until its natural expiry."""
    decoded = decode_access_token(credentials.credentials, settings)
    await token_revocation.revoke(decoded.jti, decoded.expires_at)

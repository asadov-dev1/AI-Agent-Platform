"""Public single sign-on endpoints (no bearer token: they ARE the login)."""
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import Settings, get_settings
from app.database.session import get_db_session
from app.repositories.device_repository import DeviceRepository
from app.repositories.organization_repository import OrganizationRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import TokenResponse
from app.schemas.organizations import SsoCallbackRequest
from app.services.audit_service import AuditService
from app.services.authentication_service import AuthenticationService
from app.services.sso_service import SsoService

router = APIRouter(prefix="/api/v1/sso", tags=["sso"])
_settings = get_settings()


@router.get("/{slug}/start")
async def sso_start(
    slug: str, redirect_uri: str = Query(min_length=1, max_length=512),
    session: AsyncSession = Depends(get_db_session),
    _rl: None = Depends(rate_limiter("sso_start", _settings.rate_limit_login_per_minute)),
) -> dict:
    """Returns the identity provider URL to send the browser to."""
    return await SsoService(session).start(slug.lower(), redirect_uri)


@router.post("/callback", response_model=TokenResponse)
async def sso_callback(
    payload: SsoCallbackRequest, request: Request,
    session: AsyncSession = Depends(get_db_session), settings: Settings = Depends(get_settings),
    _rl: None = Depends(rate_limiter("sso_callback", _settings.rate_limit_login_per_minute)),
) -> TokenResponse:
    user_id = await SsoService(session, settings).complete(payload.code, payload.state, payload.redirect_uri, request)
    auth = AuthenticationService(
        UserRepository(session), RefreshTokenRepository(session), settings, DeviceRepository(session)
    )
    access, refresh = await auth.sign_in_verified_user(user_id)
    await AuditService(session).record("auth.login", actor_user_id=user_id, details={"method": "sso"}, request=request)
    await session.commit()
    return TokenResponse(access_token=access, refresh_token=refresh)

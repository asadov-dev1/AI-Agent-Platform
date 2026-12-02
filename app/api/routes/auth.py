from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.rate_limit import rate_limiter
from app.cache import token_revocation
from app.core.config import Settings, get_settings
from app.core.exceptions import (
    AuthenticationError, MfaCodeRequiredError, SessionPolicyExpiredError, TokenReuseDetectedError,
)
from app.core.permissions import permissions_for_role
from app.core.security import decode_access_token
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.device_repository import DeviceRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.schemas.admin import MeResponse
from app.schemas.auth import LoginRequest, PasswordChangeRequest, RefreshRequest, RegisterRequest, TokenResponse
from app.repositories.organization_repository import OrganizationRepository
from app.services.mfa_service import MfaService
from app.services.audit_service import FAILURE, AuditService
from app.services.authentication_service import AuthenticationService

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

_settings = get_settings()
_bearer = HTTPBearer()


def _service(session: AsyncSession, settings: Settings) -> AuthenticationService:
    return AuthenticationService(
        UserRepository(session), RefreshTokenRepository(session), settings,
        DeviceRepository(session), MfaService(session, settings), OrganizationRepository(session),
    )


@router.post("/register", status_code=201)
async def register(
    payload: RegisterRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    _rate_limit: None = Depends(rate_limiter("register", _settings.rate_limit_login_per_minute)),
) -> dict:
    from app.services.platform_settings_service import get_settings_document

    policy = (await get_settings_document(session)).registration
    if policy.mode == "closed":
        from app.core.exceptions import AuthorizationError

        raise AuthorizationError(policy.message or "Registration is currently closed")
    service = _service(session, settings)
    user_id = await service.register(payload.username, payload.password)
    await AuditService(session).record(
        "auth.register",
        actor_user_id=user_id,
        resource_type="user",
        resource_id=user_id,
        request=request,
    )
    await session.commit()
    return {"user_id": user_id, "username": payload.username}


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
    _rate_limit: None = Depends(rate_limiter("login", _settings.rate_limit_login_per_minute)),
) -> TokenResponse:
    service = _service(session, settings)
    try:
        access_token, refresh_token = await service.login(
            payload.username, payload.password, payload.device, payload.mfa_code
        )
    except MfaCodeRequiredError:
        raise  # not a failure: the client resubmits with the code
    except AuthenticationError:
        # Audited and committed before the 401 propagates. The submitted
        # username is deliberately not stored: on a failed login it is
        # untrusted input and routinely holds a mistyped password.
        await AuditService(session).record("auth.login", outcome=FAILURE, request=request)
        await session.commit()
        raise
    decoded = decode_access_token(access_token, settings)
    await AuditService(session).record(
        "auth.login", actor_user_id=decoded.user_id, request=request
    )
    await session.commit()
    return TokenResponse(access_token=access_token, refresh_token=refresh_token)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(
    payload: RefreshRequest,
    request: Request,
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
    except SessionPolicyExpiredError:
        await session.commit()  # persists the family revocation
        raise
    except TokenReuseDetectedError:
        # The service has just revoked the whole token family. Without this
        # commit the session is discarded with the failed request and the
        # revocation is rolled back -- detection would work only on paper.
        await AuditService(session).record(
            "auth.refresh_token_reuse", outcome=FAILURE, request=request
        )
        await session.commit()
        raise
    await session.commit()
    return TokenResponse(access_token=access_token, refresh_token=new_refresh_token)


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
    settings: Settings = Depends(get_settings),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    """Revokes the presented token immediately (Sec. 12: logout,
    token revocation) -- it stops working right away rather than
    remaining valid until its natural expiry."""
    decoded = decode_access_token(credentials.credentials, settings)
    await token_revocation.revoke(decoded.jti, decoded.expires_at)
    await AuditService(session).record(
        "auth.logout", actor_user_id=current_user.id, request=request
    )
    await session.commit()


@router.get("/me", response_model=MeResponse)
async def me(current_user: User = Depends(get_current_user)) -> MeResponse:
    """The authenticated account and the platform permissions its role
    grants. Clients use this to decide what to SHOW; the server enforces
    every permission again on each request."""
    return MeResponse(
        id=current_user.id,
        username=current_user.username,
        role=current_user.role,
        permissions=sorted(p.value for p in permissions_for_role(current_user.role)),
        created_at=current_user.created_at,
        must_change_password=current_user.must_change_password,
    )


@router.post("/password", status_code=204)
async def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
    settings: Settings = Depends(get_settings),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(rate_limiter("password_change", _settings.rate_limit_login_per_minute)),
) -> None:
    """Replaces the caller's password (required on first super-admin
    login and after an administrator-forced reset). Every other session
    of the account is ended; the current one stays signed in."""
    from app.core.security import hash_password_async, verify_password_async

    if not await verify_password_async(payload.current_password, current_user.password_hash):
        await AuditService(session).record(
            "auth.password_change", actor_user_id=current_user.id, outcome=FAILURE, request=request
        )
        await session.commit()
        raise AuthenticationError("Current password is incorrect")
    if payload.new_password == payload.current_password:
        from app.core.exceptions import ValidationAppError

        raise ValidationAppError("The new password must differ from the current one")
    decoded = decode_access_token(credentials.credentials, settings)
    current_user.password_hash = await hash_password_async(payload.new_password)
    current_user.must_change_password = False
    await RefreshTokenRepository(session).revoke_all_for_user(
        current_user.id, except_family=decoded.session_id
    )
    await AuditService(session).record(
        "auth.password_change", actor_user_id=current_user.id, resource_type="user",
        resource_id=current_user.id, request=request,
    )
    await session.commit()

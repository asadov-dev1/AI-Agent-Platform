"""Account security: multi-factor authentication and session management."""
from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.schemas.organizations import (
    MfaCodeRequest, MfaDisableRequest, MfaSetupResponse, MfaStatusResponse, RecoveryCodesResponse,
    SessionResponse,
)
from app.services.audit_service import AuditService
from app.services.mfa_service import MfaService

router = APIRouter(prefix="/api/v1/auth", tags=["account-security"])
_settings = get_settings()


@router.get("/mfa", response_model=MfaStatusResponse)
async def mfa_status(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    return MfaStatusResponse(**await MfaService(session).status(user.id))


@router.post("/mfa/setup", response_model=MfaSetupResponse)
async def mfa_setup(
    request: Request, user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rl: None = Depends(rate_limiter("mfa_setup", 10)),
):
    result = await MfaService(session).begin_setup(user)
    await session.commit()
    return MfaSetupResponse(**result)


@router.post("/mfa/enable", response_model=RecoveryCodesResponse)
async def mfa_enable(
    payload: MfaCodeRequest, request: Request, user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session), _rl: None = Depends(rate_limiter("mfa_verify", 10)),
):
    codes = await MfaService(session).confirm_setup(user, payload.code)
    await AuditService(session).record("auth.mfa_enabled", actor_user_id=user.id, request=request)
    await session.commit()
    return RecoveryCodesResponse(recovery_codes=codes)


@router.post("/mfa/disable", status_code=status.HTTP_204_NO_CONTENT)
async def mfa_disable(
    payload: MfaDisableRequest, request: Request, user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session), _rl: None = Depends(rate_limiter("mfa_verify", 10)),
) -> Response:
    await MfaService(session).disable(user, payload.password, payload.code)
    await AuditService(session).record("auth.mfa_disabled", actor_user_id=user.id, request=request)
    await session.commit()
    return Response(status_code=204)


@router.post("/mfa/recovery-codes", response_model=RecoveryCodesResponse)
async def mfa_regenerate(
    payload: MfaCodeRequest, request: Request, user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session), _rl: None = Depends(rate_limiter("mfa_verify", 10)),
):
    codes = await MfaService(session).regenerate_recovery_codes(user, payload.code)
    await AuditService(session).record("auth.mfa_recovery_regenerated", actor_user_id=user.id, request=request)
    await session.commit()
    return RecoveryCodesResponse(recovery_codes=codes)


@router.get("/sessions", response_model=list[SessionResponse])
async def list_sessions(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    return [SessionResponse(**s) for s in await RefreshTokenRepository(session).list_sessions(user.id)]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_session(
    session_id: str, request: Request, user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    from app.core.exceptions import NotFoundError

    if not await RefreshTokenRepository(session).revoke_session(user.id, session_id[:36]):
        raise NotFoundError("Session not found")
    await AuditService(session).record("auth.session_revoked", actor_user_id=user.id, request=request)
    await session.commit()
    return Response(status_code=204)


@router.delete("/sessions", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_all_sessions(
    request: Request, user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> Response:
    """Sign out everywhere: ends every refresh session (access tokens
    already issued lapse at their short natural expiry)."""
    await RefreshTokenRepository(session).revoke_all_for_user(user.id)
    await AuditService(session).record("auth.sessions_revoked_all", actor_user_id=user.id, request=request)
    await session.commit()
    return Response(status_code=204)

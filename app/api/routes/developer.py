"""Developer-portal backend: API-key management (and, in
app/api/routes/developer_webhooks.py, webhooks).

These routes require an interactive login (a JWT). An API key cannot
manage keys: ``/api/v1/developer`` is outside the key surface
(app/core/api_scopes.py), so a leaked key can never mint a better one.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.api.dependencies.rate_limit import rate_limiter
from app.cache import api_key_usage
from app.core.api_scopes import RESOURCES, SCOPES
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.database.session import get_db_session
from app.domain.developer.models import ApiKey
from app.domain.users.models import User
from app.repositories.api_key_repository import ApiKeyRepository
from app.schemas.developer import (
    ApiKeyCreatedResponse, ApiKeyCreateRequest, ApiKeyResponse, ApiKeyRotatedResponse,
    ApiKeyRotateRequest, ApiKeyUsageResponse, PublicMeResponse, ScopeInfo,
)
from app.services.api_key_service import ApiKeyService, key_status

router = APIRouter(prefix="/api/v1/developer", tags=["developer"])
public_router = APIRouter(prefix="/api/v1/public", tags=["public"])
_settings = get_settings()

KeyIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


def _view(key: ApiKey) -> ApiKeyResponse:
    out = ApiKeyResponse.model_validate(key)
    out.status = key_status(key)
    return out


def _created(key: ApiKey, plaintext: str) -> ApiKeyCreatedResponse:
    return ApiKeyCreatedResponse(**_view(key).model_dump(), key=plaintext)


@router.get("/scopes", response_model=list[ScopeInfo])
async def list_scopes(current_user: User = Depends(get_current_user)) -> list[ScopeInfo]:
    return [
        ScopeInfo(scope=s, description=f"{RESOURCES[s.split(':')[0]]} ({s.split(':')[1]})")
        for s in SCOPES
    ]


@router.post(
    "/keys", response_model=ApiKeyCreatedResponse, status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limiter("api_key_manage", 20))],
)
async def create_key(
    payload: ApiKeyCreateRequest, request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ApiKeyCreatedResponse:
    key, plaintext = await ApiKeyService(session, _settings).create(current_user.id, payload, request)
    await session.commit()
    return _created(key, plaintext)


@router.get("/keys", response_model=list[ApiKeyResponse])
async def list_keys(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ApiKeyResponse]:
    return [_view(k) for k in await ApiKeyRepository(session).list_for_user(current_user.id)]


@router.post(
    "/keys/{key_id}/rotate", response_model=ApiKeyRotatedResponse,
    dependencies=[Depends(rate_limiter("api_key_manage", 20))],
)
async def rotate_key(
    key_id: KeyIdPath, request: Request, payload: ApiKeyRotateRequest | None = None,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ApiKeyRotatedResponse:
    grace = payload.grace_hours if payload else None
    new, plaintext, old = await ApiKeyService(session, _settings).rotate(
        current_user.id, key_id, grace, request
    )
    await session.commit()
    return ApiKeyRotatedResponse(new_key=_created(new, plaintext), old_key=_view(old))


@router.delete("/keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_key(
    key_id: KeyIdPath, request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    await ApiKeyService(session, _settings).revoke(current_user.id, key_id, request)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/keys/{key_id}/usage", response_model=ApiKeyUsageResponse)
async def key_usage(
    key_id: KeyIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ApiKeyUsageResponse:
    if await ApiKeyRepository(session).get(current_user.id, key_id) is None:
        raise NotFoundError("API key not found")
    return ApiKeyUsageResponse(key_id=key_id, days=await api_key_usage.daily_usage(key_id))


@public_router.get("/me", response_model=PublicMeResponse)
async def public_me(
    request: Request, current_user: User = Depends(get_current_user)
) -> PublicMeResponse:
    """Who is calling and with what authority. Works for API keys (the
    intended use: SDKs and the MCP server discover granted scopes here)."""
    key: ApiKey | None = getattr(request.state, "api_key", None)
    if key is None:
        raise NotFoundError("This endpoint is for API-key callers")
    return PublicMeResponse(
        user_id=current_user.id, username=current_user.username, key_id=key.id,
        key_prefix=key.key_prefix, name=key.name, scopes=list(key.scopes or []),
        rate_limit_per_minute=key.rate_limit_per_minute, expires_at=key.expires_at,
    )

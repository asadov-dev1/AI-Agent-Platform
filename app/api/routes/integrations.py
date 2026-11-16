"""Integration connector management: credentials, OAuth and health.

Deliberately NOT part of the API-key surface: credential handling needs
an interactive login. Credentials are write-only; responses carry only a
hint."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.marketplace import (
    ConnectionStatus,
    CredentialRequest,
    OAuthCallbackRequest,
    OAuthStartRequest,
)
from app.services.integration_service import IntegrationService

router = APIRouter(prefix="/api/v1/integrations", tags=["integrations"])
_settings = get_settings()
IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


class OAuthStartResponse(BaseModel):
    authorize_url: str


@router.get("/{install_id}", response_model=ConnectionStatus)
async def connection_status(install_id: IdPath, current_user: User = Depends(get_current_user),
                            session: AsyncSession = Depends(get_db_session)) -> dict:
    return await IntegrationService(session).status(install_id, current_user.id)


@router.put("/{install_id}/credentials", response_model=ConnectionStatus)
async def put_credentials(
    install_id: IdPath, payload: CredentialRequest, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("integration_credentials", _settings.rate_limit_project_create_per_minute)),
) -> dict:
    result = await IntegrationService(session).set_credentials(
        install_id, current_user.id, api_key=payload.api_key,
        client_id=payload.client_id, client_secret=payload.client_secret,
    )
    await session.commit()
    return result


@router.delete("/{install_id}/credentials", status_code=status.HTTP_204_NO_CONTENT)
async def delete_credentials(install_id: IdPath, current_user: User = Depends(get_current_user),
                             session: AsyncSession = Depends(get_db_session)) -> None:
    await IntegrationService(session).delete_credentials(install_id, current_user.id)
    await session.commit()


@router.post("/{install_id}/oauth/start", response_model=OAuthStartResponse)
async def oauth_start(install_id: IdPath, payload: OAuthStartRequest, current_user: User = Depends(get_current_user),
                      session: AsyncSession = Depends(get_db_session)) -> OAuthStartResponse:
    url = await IntegrationService(session).oauth_start(install_id, current_user.id, payload.redirect_uri)
    return OAuthStartResponse(authorize_url=url)


@router.post("/{install_id}/oauth/callback", response_model=ConnectionStatus)
async def oauth_callback(
    install_id: IdPath, payload: OAuthCallbackRequest, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("integration_oauth", _settings.rate_limit_project_create_per_minute)),
) -> dict:
    result = await IntegrationService(session).oauth_callback(
        install_id, current_user.id, code=payload.code, state=payload.state, redirect_uri=payload.redirect_uri
    )
    await session.commit()
    return result


@router.post("/{install_id}/health", response_model=ConnectionStatus)
async def health(
    install_id: IdPath, current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("integration_health", _settings.rate_limit_project_create_per_minute)),
) -> dict:
    result = await IntegrationService(session).health_check(install_id, current_user.id)
    await session.commit()
    return result

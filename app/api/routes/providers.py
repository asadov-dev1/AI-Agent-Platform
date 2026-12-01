"""Provider Management: available providers/models with live circuit
state, and the caller's own default-model and fallback preferences.

Read-only for provider configuration: keys, base URLs and the allow-list
stay operator-controlled (environment). A user can only choose among
permitted models, and only for their own account."""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.routes.catalog import _derive_display_name
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.providers import ModelPreferences, ModelPreferencesUpdate, ProviderOverview
from app.services.provider_settings_service import ProviderSettingsService

router = APIRouter(prefix="/api/v1/providers", tags=["providers"])


@router.get("", response_model=ProviderOverview)
async def provider_overview(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    settings=Depends(get_settings),
) -> ProviderOverview:
    service = ProviderSettingsService(session, settings)
    data = service.overview()
    for model in data["models"]:
        model["display_name"] = _derive_display_name(model["model_id"])
    return ProviderOverview(**data, preferences=await service.get_preferences(current_user.id))


@router.get("/preferences", response_model=ModelPreferences)
async def get_preferences(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    settings=Depends(get_settings),
) -> ModelPreferences:
    return ModelPreferences(**await ProviderSettingsService(session, settings).get_preferences(current_user.id))


@router.put("/preferences", response_model=ModelPreferences)
async def update_preferences(
    payload: ModelPreferencesUpdate,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    settings=Depends(get_settings),
) -> ModelPreferences:
    result = await ProviderSettingsService(session, settings).update_preferences(
        current_user.id, payload.default_model, payload.fallback_models
    )
    await session.commit()
    return ModelPreferences(**result)

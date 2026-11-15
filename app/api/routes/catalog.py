from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.catalog import AgentCatalogEntry, ModelCatalogEntry
from app.agents.registry import _REGISTRY
from app.agents.model_router import ModelRouter

router = APIRouter(prefix="/api/v1", tags=["catalog"])


@router.get("/models", response_model=list[ModelCatalogEntry])
async def list_models(
    current_user: User = Depends(get_current_user),
    settings = Depends(get_settings),
) -> list[ModelCatalogEntry]:
    """List available models for manual selection."""
    router = ModelRouter(settings)
    allowed_models = sorted(router._allowed_models)
    return [
        ModelCatalogEntry(
            model_id=model_id,
            display_name=_derive_display_name(model_id),
        )
        for model_id in allowed_models
    ]


@router.get("/agents", response_model=list[AgentCatalogEntry])
async def list_agents(
    current_user: User = Depends(get_current_user),
) -> list[AgentCatalogEntry]:
    """List available agents for manual selection."""
    return [
        AgentCatalogEntry(
            agent_id=agent.id,
            display_name=agent.display_name,
            description=agent.public_description,
            capabilities=agent.public_capabilities,
        )
        for agent in _REGISTRY.values()
    ]


def _derive_display_name(model_id: str) -> str:
    """Derive a human-readable display name from model ID."""
    parts = model_id.split("/")
    if len(parts) >= 2:
        # e.g., "deepseek/deepseek-chat" -> "DeepSeek Chat"
        provider = parts[0].capitalize()
        name = parts[1].replace("-", " ").replace("_", " ").title()
        return f"{provider} {name}"
    return model_id.replace("-", " ").replace("_", " ").title()
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.catalog import AgentCatalogEntry, ModelCatalogEntry, ToolCatalogEntry
from app.repositories.agent_repository import AgentRepository
from app.services.agent_catalog_service import custom_agent_ref
from app.tools.registry import ToolRegistry
from app.agents.registry import _REGISTRY
from app.agents.model_router import ModelRouter

router = APIRouter(prefix="/api/v1", tags=["catalog"])


@router.get("/models", response_model=list[ModelCatalogEntry])
async def list_models(
    current_user: User = Depends(get_current_user),
    settings = Depends(get_settings),
) -> list[ModelCatalogEntry]:
    """Models available for manual selection, with the routing tier each
    serves, its configured price and its fallback chain."""
    return [
        ModelCatalogEntry(display_name=_derive_display_name(entry["model_id"]), **entry)
        for entry in ModelRouter(settings).catalog()
    ]


@router.get("/agents", response_model=list[AgentCatalogEntry])
async def list_agents(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[AgentCatalogEntry]:
    """Every agent the caller can select: the built-in agents, their own
    custom agents, and marketplace agents they installed."""
    entries = [
        AgentCatalogEntry(
            agent_id=agent.id,
            display_name=agent.display_name,
            description=agent.public_description,
            capabilities=agent.public_capabilities,
        )
        for agent in _REGISTRY.values()
    ]
    repo = AgentRepository(session)
    for source, agents in (
        ("custom", await repo.list_owned(current_user.id)),
        ("installed", await repo.list_installed(current_user.id)),
        ("shared", await repo.list_org_shared(current_user.id)),
    ):
        entries.extend(
            AgentCatalogEntry(
                agent_id=custom_agent_ref(agent.id),
                display_name=agent.name,
                description=agent.description,
                capabilities=(),
                source=source,
            )
            for agent in agents
        )
    return entries


@router.get("/tools", response_model=list[ToolCatalogEntry])
async def list_tools(current_user: User = Depends(get_current_user)) -> list[ToolCatalogEntry]:
    """The platform's tools: what a custom agent can be granted."""
    return [
        ToolCatalogEntry(
            tool_id=tool.id,
            description=tool.description,
            risk_level=tool.risk_level.value,
            requires_approval=tool.requires_approval,
        )
        for tool in ToolRegistry().list_tools()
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
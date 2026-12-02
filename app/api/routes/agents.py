"""Custom agents, the marketplace, and moderation."""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.model_router import ModelRouter
from app.api.dependencies.auth import get_current_user, require_permission
from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import ValidationAppError
from app.core.permissions import Permission
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.agent_repository import AgentRepository
from app.schemas.agents import (
    AgentCreateRequest,
    AgentResponse,
    AgentReviewRequest,
    AgentUpdateRequest,
    MarketplaceAgentResponse,
)
from app.services.agent_catalog_service import AgentCatalogService, custom_agent_ref

router = APIRouter(prefix="/api/v1/agents", tags=["agents"])
marketplace_router = APIRouter(prefix="/api/v1/marketplace", tags=["marketplace"])
_settings = get_settings()

AgentIdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]


def _agent_response(agent) -> AgentResponse:
    return AgentResponse(
        id=agent.id,
        agent_ref=custom_agent_ref(agent.id),
        owner_id=agent.owner_id,
        name=agent.name,
        description=agent.description,
        # A marketplace agent's prompt belongs to its publisher.
        system_prompt="" if agent.marketplace_managed else agent.system_prompt,
        marketplace_managed=agent.marketplace_managed,
        allowed_tool_ids=list(agent.allowed_tool_ids),
        default_model=agent.default_model,
        visibility=agent.visibility,
        review_status=agent.review_status,
        review_note=agent.review_note,
        install_count=agent.install_count,
        created_at=agent.created_at,
        updated_at=agent.updated_at,
    )


def _listing(agent, installed: set[int], user_id: int) -> MarketplaceAgentResponse:
    return MarketplaceAgentResponse(
        id=agent.id,
        agent_ref=custom_agent_ref(agent.id),
        name=agent.name,
        description=agent.description,
        allowed_tool_ids=list(agent.allowed_tool_ids),
        install_count=agent.install_count,
        installed=agent.id in installed,
        is_own=agent.owner_id == user_id,
    )


def _check_model(model: str | None) -> None:
    if model is not None and not ModelRouter(_settings).is_allowed_model(model):
        raise ValidationAppError(f"Model not permitted: {model}")


@router.post("/custom", response_model=AgentResponse, status_code=status.HTTP_201_CREATED)
async def create_agent(
    payload: AgentCreateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("agent_create", _settings.rate_limit_project_create_per_minute)
    ),
) -> AgentResponse:
    _check_model(payload.default_model)
    agent = await AgentCatalogService(session).create(current_user.id, **payload.model_dump())
    response = _agent_response(agent)
    await session.commit()
    return response


@router.get("/custom", response_model=list[AgentResponse])
async def list_my_agents(
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[AgentResponse]:
    return [_agent_response(a) for a in await AgentRepository(session).list_owned(current_user.id)]


@router.get("/custom/{agent_id}", response_model=AgentResponse)
async def get_my_agent(
    agent_id: AgentIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> AgentResponse:
    return _agent_response(await AgentCatalogService(session).get_owned(agent_id, current_user.id))


@router.patch("/custom/{agent_id}", response_model=AgentResponse)
async def update_agent(
    agent_id: AgentIdPath,
    payload: AgentUpdateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> AgentResponse:
    changes = payload.model_dump(exclude_unset=True)
    for required in ("name", "system_prompt", "allowed_tool_ids", "description"):
        if required in changes and changes[required] is None:
            raise ValidationAppError(f"{required} cannot be null")
    _check_model(changes.get("default_model"))
    agent = await AgentCatalogService(session).update(agent_id, current_user.id, changes)
    response = _agent_response(agent)
    await session.commit()
    return response


@router.delete("/custom/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_agent(
    agent_id: AgentIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    await AgentCatalogService(session).delete(agent_id, current_user.id)
    await session.commit()


@router.post("/custom/{agent_id}/publish", response_model=AgentResponse)
async def publish_agent(
    agent_id: AgentIdPath,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> AgentResponse:
    """Submits the agent for moderation. It appears in the marketplace
    only after a moderator approves it."""
    agent = await AgentCatalogService(session).request_publication(
        agent_id, current_user.id, request=request
    )
    response = _agent_response(agent)
    await session.commit()
    return response


@router.post("/custom/{agent_id}/unpublish", response_model=AgentResponse)
async def unpublish_agent(
    agent_id: AgentIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> AgentResponse:
    agent = await AgentCatalogService(session).unpublish(agent_id, current_user.id)
    response = _agent_response(agent)
    await session.commit()
    return response


# --- marketplace ----------------------------------------------------------


@marketplace_router.get("/agents", response_model=list[MarketplaceAgentResponse])
async def list_marketplace(
    search: str | None = Query(default=None, min_length=1, max_length=80),
    offset: int = Query(default=0, ge=0, le=10_000),
    limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[MarketplaceAgentResponse]:
    """Published agents, most installed first."""
    repo = AgentRepository(session)
    agents = await repo.list_marketplace(search=search, offset=offset, limit=limit)
    installed = await repo.installed_ids(current_user.id)
    return [_listing(a, installed, current_user.id) for a in agents]


@marketplace_router.post("/agents/{agent_id}/install", response_model=MarketplaceAgentResponse)
async def install_agent(
    agent_id: AgentIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> MarketplaceAgentResponse:
    agent = await AgentCatalogService(session).install(agent_id, current_user.id)
    response = _listing(agent, {agent.id}, current_user.id)
    await session.commit()
    return response


@marketplace_router.delete(
    "/agents/{agent_id}/install", status_code=status.HTTP_204_NO_CONTENT
)
async def uninstall_agent(
    agent_id: AgentIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    await AgentCatalogService(session).uninstall(agent_id, current_user.id)
    await session.commit()


# --- moderation -----------------------------------------------------------


@router.get("/moderation/pending", response_model=list[AgentResponse])
async def list_pending_review(
    limit: int = Query(default=50, ge=1, le=100),
    _moderator: User = Depends(require_permission(Permission.admin_agents_moderate)),
    session: AsyncSession = Depends(get_db_session),
) -> list[AgentResponse]:
    return [_agent_response(a) for a in await AgentRepository(session).list_pending_review(limit)]


@router.post("/moderation/{agent_id}/review", response_model=AgentResponse)
async def review_agent(
    agent_id: AgentIdPath,
    payload: AgentReviewRequest,
    request: Request,
    moderator: User = Depends(require_permission(Permission.admin_agents_moderate)),
    session: AsyncSession = Depends(get_db_session),
) -> AgentResponse:
    agent = await AgentCatalogService(session).review(
        agent_id, moderator.id, approve=payload.approve, note=payload.note, request=request
    )
    response = _agent_response(agent)
    await session.commit()
    return response

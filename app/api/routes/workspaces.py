from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.model_router import ModelRouter
from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.services.agent_catalog_service import AgentCatalogService
from app.repositories.workspace_repository import (
    ProjectMemberRepository,
    ProjectRepository,
    WorkspaceMemberRepository,
    WorkspaceRepository,
)
from app.schemas.workspaces import (
    ProjectCreateRequest,
    ProjectMemberAddRequest,
    ProjectMemberResponse,
    ProjectResponse,
    ProjectUpdateRequest,
    WorkspaceCreateRequest,
    WorkspaceMemberAddRequest,
    WorkspaceMemberResponse,
    WorkspaceResponse,
    WorkspaceUpdateRequest,
)
from app.core.exceptions import NotFoundError, ValidationAppError
from app.domain.workspaces.models import Workspace

router = APIRouter(prefix="/api/v1/workspaces", tags=["workspaces"])
_settings = get_settings()


def _workspace_service(session: AsyncSession) -> WorkspaceRepository:
    return WorkspaceRepository(session)


def _workspace_member_service(session: AsyncSession) -> WorkspaceMemberRepository:
    return WorkspaceMemberRepository(session)


def _project_service(session: AsyncSession) -> ProjectRepository:
    return ProjectRepository(session)


def _project_member_service(session: AsyncSession) -> ProjectMemberRepository:
    return ProjectMemberRepository(session)


async def _require_org_member(session: AsyncSession, organization_id: int | None, user_id: int) -> None:
    """Tenant boundary: an organization's workspaces and projects admit
    only active members of that organization, whoever is adding them."""
    if organization_id is None:
        return
    from app.repositories.organization_repository import OrganizationMemberRepository

    if await OrganizationMemberRepository(session).get(organization_id, user_id) is None:
        raise ValidationAppError("Only members of the organization can be added to its workspaces")


# Workspace endpoints


@router.post("", response_model=WorkspaceResponse, status_code=status.HTTP_201_CREATED)
async def create_workspace(
    payload: WorkspaceCreateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("workspace_create", _settings.rate_limit_workspace_create_per_minute)
    ),
) -> WorkspaceResponse:
    workspace = await _workspace_service(session).create(
        owner_id=current_user.id,
        name=payload.name,
        description=payload.description,
    )
    # Validate before commit to avoid MissingGreenlet error
    response = WorkspaceResponse.model_validate(workspace, context={"member_role": "owner"})
    await session.commit()
    return response


@router.get("", response_model=list[WorkspaceResponse])
async def list_workspaces(
    before_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[WorkspaceResponse]:
    """List workspaces where the current user is a member, newest first."""
    workspaces = await _workspace_service(session).list_page_for_user(
        current_user.id, before_id=before_id, limit=limit
    )
    return [
        WorkspaceResponse.model_validate(w, context={"member_role": "owner" if w.owner_id == current_user.id else "member"})
        for w in workspaces
    ]


@router.get("/{workspace_id}", response_model=WorkspaceResponse)
async def get_workspace(
    workspace_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkspaceResponse:
    workspace = await _workspace_service(session).get_accessible(workspace_id, current_user.id)
    if workspace is None:
        raise NotFoundError("Workspace not found")

    # Determine user's role in workspace
    member = await _workspace_member_service(session).get(workspace_id, current_user.id)
    member_role = member.role if member else None

    return WorkspaceResponse.model_validate(workspace, context={"member_role": member_role})


@router.patch("/{workspace_id}", response_model=WorkspaceResponse)
async def update_workspace(
    workspace_id: int,
    payload: WorkspaceUpdateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkspaceResponse:
    workspace = await _workspace_service(session).get_owned(workspace_id, current_user.id)
    if workspace is None:
        raise NotFoundError("Workspace not found")

    updated = await _workspace_service(session).update(
        workspace_id,
        name=payload.name,
        description=payload.description,
    )
    # Validate before commit to avoid MissingGreenlet error
    response = WorkspaceResponse.model_validate(updated, context={"member_role": "owner"})
    await session.commit()
    return response


@router.delete("/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace(
    workspace_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    workspace = await _workspace_service(session).get_owned(workspace_id, current_user.id)
    if workspace is None:
        raise NotFoundError("Workspace not found")

    await _workspace_service(session).delete(workspace_id)
    await session.commit()


# Workspace members


@router.get("/{workspace_id}/members", response_model=list[WorkspaceMemberResponse])
async def list_workspace_members(
    workspace_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[WorkspaceMemberResponse]:
    workspace = await _workspace_service(session).get_accessible(workspace_id, current_user.id)
    if workspace is None:
        raise NotFoundError("Workspace not found")

    members = await _workspace_member_service(session).list_for_workspace(workspace_id)
    from app.repositories.user_repository import UserRepository
    user_repo = UserRepository(session)
    result = []
    for member in members:
        user = await user_repo.get_by_id(member.user_id)
        if user:
            result.append(
                WorkspaceMemberResponse(
                    user_id=user.id,
                    username=user.username,
                    role=member.role,
                    created_at=member.created_at,
                )
            )
    return result


@router.post("/{workspace_id}/members", response_model=WorkspaceMemberResponse, status_code=status.HTTP_201_CREATED)
async def add_workspace_member(
    workspace_id: int,
    payload: WorkspaceMemberAddRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorkspaceMemberResponse:
    workspace = await _workspace_service(session).get_owned(workspace_id, current_user.id)
    if workspace is None:
        raise NotFoundError("Workspace not found")

    # Check if user exists
    from app.repositories.user_repository import UserRepository
    user_repo = UserRepository(session)
    user = await user_repo.get_by_id(payload.user_id)
    if user is None:
        raise NotFoundError("User not found")

    await _require_org_member(session, workspace.organization_id, payload.user_id)

    member = await _workspace_member_service(session).add(
        workspace_id=workspace_id,
        user_id=payload.user_id,
        role=payload.role,
    )
    await session.commit()

    return WorkspaceMemberResponse(
        user_id=user.id,
        username=user.username,
        role=member.role,
        created_at=member.created_at,
    )


@router.delete("/{workspace_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_workspace_member(
    workspace_id: int,
    user_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    workspace = await _workspace_service(session).get_owned(workspace_id, current_user.id)
    if workspace is None:
        raise NotFoundError("Workspace not found")

    if user_id == current_user.id:
        raise ValidationAppError("Cannot remove yourself from workspace you own")

    removed = await _workspace_member_service(session).remove(workspace_id, user_id)
    if not removed:
        raise NotFoundError("Member not found")

    await session.commit()


# Project endpoints


project_router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


@project_router.post("", response_model=ProjectResponse, status_code=status.HTTP_201_CREATED)
async def create_project(
    payload: ProjectCreateRequest,
    workspace_id: int = Query(..., ge=1),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("project_create", _settings.rate_limit_project_create_per_minute)
    ),
) -> ProjectResponse:
    # Verify workspace ownership
    workspace = await _workspace_service(session).get_owned(workspace_id, current_user.id)
    if workspace is None:
        raise NotFoundError("Workspace not found")

    project = await _project_service(session).create(
        workspace_id=workspace_id,
        owner_id=current_user.id,
        name=payload.name,
        description=payload.description,
    )
    # Validate before commit to avoid MissingGreenlet error
    response = ProjectResponse.model_validate(project, context={"member_role": "owner"})
    await session.commit()
    return response


@project_router.get("", response_model=list[ProjectResponse])
async def list_projects(
    workspace_id: int | None = Query(default=None, ge=1),
    before_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ProjectResponse]:
    if workspace_id is not None:
        # List projects in a specific workspace where user is a member
        workspace = await _workspace_service(session).get_accessible(workspace_id, current_user.id)
        if workspace is None:
            raise NotFoundError("Workspace not found")
        projects = await _project_service(session).list_for_workspace(
            workspace_id, current_user.id, before_id, limit
        )
    else:
        # List all projects where user is a member
        projects = await _project_service(session).list_page_for_user(
            current_user.id, before_id=before_id, limit=limit
        )

    return [
        ProjectResponse.model_validate(p, context={"member_role": "owner" if p.owner_id == current_user.id else "member"})
        for p in projects
    ]


@project_router.get("/{project_id}", response_model=ProjectResponse)
async def get_project(
    project_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ProjectResponse:
    project = await _project_service(session).get_accessible(project_id, current_user.id)
    if project is None:
        raise NotFoundError("Project not found")

    # Determine user's role in project
    member = await _project_member_service(session).get(project_id, current_user.id)
    member_role = member.role if member else None

    return ProjectResponse.model_validate(project, context={"member_role": member_role})


async def _validated_project_config(
    session: AsyncSession, payload: ProjectUpdateRequest, user_id: int
) -> dict[str, str | None]:
    """The project-context fields the client sent, normalised ("" -> None)
    and checked: the default agent must be one the caller can use and the
    default model one the operator permits. ChatService re-checks both on
    every send, so a later policy change can never be bypassed."""
    config: dict[str, str | None] = {}
    for key in ("instructions", "default_agent_id", "default_model"):
        if key in payload.model_fields_set:
            value = getattr(payload, key)
            config[key] = value.strip() or None if isinstance(value, str) else None
    agent_ref = config.get("default_agent_id")
    if agent_ref is not None and not await AgentCatalogService(session, _settings).is_usable_agent_ref(
        agent_ref, user_id
    ):
        raise ValidationAppError(f"Unknown agent id: {agent_ref}")
    model = config.get("default_model")
    if model is not None and not ModelRouter(_settings).is_allowed_model(model):
        raise ValidationAppError(f"Model not permitted: {model}")
    return config


@project_router.patch("/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: int,
    payload: ProjectUpdateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ProjectResponse:
    project = await _project_service(session).get_owned(project_id, current_user.id)
    if project is None:
        raise NotFoundError("Project not found")

    config = await _validated_project_config(session, payload, current_user.id)
    updated = await _project_service(session).update(
        project_id,
        name=payload.name,
        description=payload.description,
        config=config,
    )
    # Validate before commit to avoid MissingGreenlet error
    response = ProjectResponse.model_validate(updated, context={"member_role": "owner"})
    await session.commit()
    return response


@project_router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    project = await _project_service(session).get_owned(project_id, current_user.id)
    if project is None:
        raise NotFoundError("Project not found")

    await _project_service(session).delete(project_id)
    await session.commit()


# Project members


@project_router.get("/{project_id}/members", response_model=list[ProjectMemberResponse])
async def list_project_members(
    project_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ProjectMemberResponse]:
    project = await _project_service(session).get_accessible(project_id, current_user.id)
    if project is None:
        raise NotFoundError("Project not found")

    members = await _project_member_service(session).list_for_project(project_id)
    from app.repositories.user_repository import UserRepository
    user_repo = UserRepository(session)
    result = []
    for member in members:
        user = await user_repo.get_by_id(member.user_id)
        if user:
            result.append(
                ProjectMemberResponse(
                    user_id=user.id,
                    username=user.username,
                    role=member.role,
                    created_at=member.created_at,
                )
            )
    return result


@project_router.post("/{project_id}/members", response_model=ProjectMemberResponse, status_code=status.HTTP_201_CREATED)
async def add_project_member(
    project_id: int,
    payload: ProjectMemberAddRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ProjectMemberResponse:
    project = await _project_service(session).get_owned(project_id, current_user.id)
    if project is None:
        raise NotFoundError("Project not found")

    # Check if user exists
    from app.repositories.user_repository import UserRepository
    user_repo = UserRepository(session)
    user = await user_repo.get_by_id(payload.user_id)
    if user is None:
        raise NotFoundError("User not found")

    project_workspace = await session.get(Workspace, project.workspace_id)
    await _require_org_member(session, project_workspace.organization_id, payload.user_id)

    member = await _project_member_service(session).add(
        project_id=project_id,
        user_id=payload.user_id,
        role=payload.role,
    )
    await session.commit()

    return ProjectMemberResponse(
        user_id=user.id,
        username=user.username,
        role=member.role,
        created_at=member.created_at,
    )


@project_router.delete("/{project_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_project_member(
    project_id: int,
    user_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> None:
    project = await _project_service(session).get_owned(project_id, current_user.id)
    if project is None:
        raise NotFoundError("Project not found")

    if user_id == current_user.id:
        raise ValidationAppError("Cannot remove yourself from project you own")

    removed = await _project_member_service(session).remove(project_id, user_id)
    if not removed:
        raise NotFoundError("Member not found")

    await session.commit()
from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import AfterIdQuery, BeforeIdQuery, ConversationIdPath
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.database.session import get_db_session
from app.domain.users.models import User
from app.services.organization_policy_service import OrganizationPolicyService
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.workspace_repository import ProjectRepository
from app.schemas.chat import MessageResponse
from app.schemas.conversations import (
    ConversationCreateRequest,
    ConversationResponse,
    ConversationUpdateRequest,
)
from app.services.audit_service import AuditService
from app.services.conversation_service import ConversationService

router = APIRouter(prefix="/api/v1/conversations", tags=["conversations"])
_settings = get_settings()


def _service(session: AsyncSession) -> ConversationService:
    return ConversationService(ConversationRepository(session), MessageRepository(session))


@router.post("", response_model=ConversationResponse, status_code=201)
async def create_conversation(
    payload: ConversationCreateRequest,
    project_id: int | None = Query(default=None, ge=1),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("conversation_create", _settings.rate_limit_conversation_create_per_minute)
    ),
) -> ConversationResponse:
    # If project_id provided, verify the caller is a member of the project
    # (any role). ProjectRepository lives in workspace_repository: projects
    # are owned by workspaces and share that module's persistence boundary.
    if project_id is not None:
        project = await ProjectRepository(session).get_accessible(project_id, current_user.id)
        if project is None:
            raise NotFoundError("Project not found")
        await OrganizationPolicyService(session).ensure_can_write(current_user.id, project_id)

    conversation = await _service(session).create_conversation(
        current_user.id, payload.title, project_id=project_id
    )
    await session.commit()
    return ConversationResponse.model_validate(conversation)


@router.get("", response_model=list[ConversationResponse])
async def list_conversations(
    project_id: int | None = Query(default=None, ge=1),
    before_id: BeforeIdQuery = None,
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[ConversationResponse]:
    """Newest first, keyset-paginated. To fetch the next page, pass the
    `id` of the last item returned as `before_id`; an empty list (or one
    shorter than `limit`) means there are no older conversations.

    If project_id is provided, only conversations in that project are returned
    (user must have access to the project).
    """
    if project_id is not None:
        project = await ProjectRepository(session).get_accessible(project_id, current_user.id)
        if project is None:
            raise NotFoundError("Project not found")
        conversations = await _service(session).list_conversations_in_project(
            current_user.id, project_id, before_id=before_id, limit=limit
        )
    else:
        conversations = await _service(session).list_conversations(
            current_user.id, before_id=before_id, limit=limit
        )
    return [ConversationResponse.model_validate(c) for c in conversations]


@router.get("/{conversation_id}", response_model=ConversationResponse)
async def get_conversation(
    conversation_id: ConversationIdPath,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> ConversationResponse:
    """One owned conversation (404 otherwise): lets a client opening a chat
    by link learn which project it belongs to."""
    conversation = await _service(session).get_owned_conversation(conversation_id, current_user.id)
    return ConversationResponse.model_validate(conversation)


@router.patch("/{conversation_id}", response_model=ConversationResponse)
async def rename_conversation(
    conversation_id: ConversationIdPath,
    payload: ConversationUpdateRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("conversation_create", _settings.rate_limit_conversation_create_per_minute)
    ),
) -> ConversationResponse:
    service = _service(session)
    existing = await service.get_owned_conversation(conversation_id, current_user.id)
    if existing.project_id is not None:
        await OrganizationPolicyService(session).ensure_can_write(
            current_user.id, existing.project_id
        )
    conversation = await service.rename_conversation(
        conversation_id, current_user.id, payload.title
    )
    await session.commit()
    return ConversationResponse.model_validate(conversation)


@router.delete("/{conversation_id}", status_code=204)
async def delete_conversation(
    conversation_id: ConversationIdPath,
    request: Request,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("conversation_create", _settings.rate_limit_conversation_create_per_minute)
    ),
) -> Response:
    service = _service(session)
    existing = await service.get_owned_conversation(conversation_id, current_user.id)
    if existing.project_id is not None:
        await OrganizationPolicyService(session).ensure_can_write(
            current_user.id, existing.project_id
        )
    await service.delete_conversation(conversation_id, current_user.id)
    await AuditService(session).record(
        "conversation.deleted",
        actor_user_id=current_user.id,
        resource_type="conversation",
        resource_id=conversation_id,
        request=request,
    )
    await session.commit()
    return Response(status_code=204)


@router.get("/{conversation_id}/messages", response_model=list[MessageResponse])
async def list_messages(
    conversation_id: ConversationIdPath,
    after_id: AfterIdQuery = 0,
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[MessageResponse]:
    # Ownership (IDOR) check happens inside the service before any rows return.
    messages = await _service(session).list_messages(
        conversation_id, current_user.id, after_id=after_id, limit=limit
    )
    return [MessageResponse.model_validate(m) for m in messages]

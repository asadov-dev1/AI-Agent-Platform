from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.agent_selector import AgentSelector
from app.agents.model_router import ModelRouter
from app.agents.task_analyzer import TaskAnalyzer
from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import ConversationIdPath
from app.api.dependencies.rate_limit import rate_limiter
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import get_settings
from app.database.session import get_db_session
from app.domain.users.models import User
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.task_analysis_repository import TaskAnalysisRepository
from app.schemas.chat import MessageResponse, SendMessageRequest
from app.repositories.file_repository import FileRepository
from app.services.agent_catalog_service import AgentCatalogService
from app.services.organization_policy_service import OrganizationPolicyService
from app.services.chat_service import ChatService
from app.services.quota_service import QuotaService
from app.workers.queue import CeleryTaskQueue

router = APIRouter(prefix="/api/v1/conversations", tags=["chat"])

_settings = get_settings()


@router.post(
    "/{conversation_id}/messages",
    response_model=MessageResponse,
    status_code=202,
)
async def send_message(
    conversation_id: ConversationIdPath,
    payload: SendMessageRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(rate_limiter("chat", _settings.rate_limit_chat_per_minute)),
) -> MessageResponse:
    service = ChatService(
        session,
        ConversationRepository(session),
        MessageRepository(session),
        TaskAnalysisRepository(session),
        TaskAnalyzer(
            OpenRouterClient(
                _settings,
                total_timeout_seconds=_settings.task_analysis_timeout_seconds,
            ),
            model=_settings.resolved_task_analysis_model,
            max_tokens=_settings.task_analysis_max_tokens,
        ),
        AgentSelector(),
        ModelRouter(_settings),
        CeleryTaskQueue(),
        ExecutionRepository(session),
        ExecutionEventRepository(session),
        OutboxRepository(session),
        quota_service=QuotaService(session, _settings),
        agent_catalog=AgentCatalogService(session, _settings),
        file_repository=FileRepository(session),
        max_attachments=_settings.max_attachments_per_message,
        org_policy=OrganizationPolicyService(session),
    )
    pending_reply = await service.send_message(
        conversation_id,
        current_user.id,
        payload.content,
        preferred_model=payload.preferred_model,
        preferred_agent_id=payload.preferred_agent_id,
        file_ids=payload.file_ids,
    )
    return MessageResponse.model_validate(pending_reply)

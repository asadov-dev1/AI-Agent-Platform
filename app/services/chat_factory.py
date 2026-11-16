"""One place that wires a ChatService with its production collaborators,
shared by the chat route and the browser-extension action endpoint so the
two cannot drift (quota, organization policy, agent catalog, routing)."""
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.agent_selector import AgentSelector
from app.agents.model_router import ModelRouter
from app.agents.task_analyzer import TaskAnalyzer
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import Settings
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.file_repository import FileRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.task_analysis_repository import TaskAnalysisRepository
from app.services.agent_catalog_service import AgentCatalogService
from app.services.chat_service import ChatService
from app.services.organization_policy_service import OrganizationPolicyService
from app.services.quota_service import QuotaService
from app.workers.queue import CeleryTaskQueue


def build_chat_service(session: AsyncSession, settings: Settings) -> ChatService:
    return ChatService(
        session,
        ConversationRepository(session),
        MessageRepository(session),
        TaskAnalysisRepository(session),
        TaskAnalyzer(
            OpenRouterClient(settings, total_timeout_seconds=settings.task_analysis_timeout_seconds),
            model=settings.resolved_task_analysis_model,
            max_tokens=settings.task_analysis_max_tokens,
        ),
        AgentSelector(),
        ModelRouter(settings),
        CeleryTaskQueue(),
        ExecutionRepository(session),
        ExecutionEventRepository(session),
        OutboxRepository(session),
        quota_service=QuotaService(session, settings),
        agent_catalog=AgentCatalogService(session, settings),
        file_repository=FileRepository(session),
        max_attachments=settings.max_attachments_per_message,
        org_policy=OrganizationPolicyService(session),
    )

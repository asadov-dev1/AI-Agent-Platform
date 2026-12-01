from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.agent_selector import AgentSelector
from app.agents.model_router import ModelRouter
from app.agents.registry import get_agent_by_id, is_known_agent_id
from app.agents.task_analyzer import TaskAnalyzer, TaskAnalysisError
from app.core.exceptions import ValidationAppError
from app.core.logging import get_logger, request_id_var
from app.domain.conversations.models import Message, MessageRole, MessageStatus
from app.domain.workspaces.models import Project
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.execution_event_repository import ExecutionEventRepository
from app.repositories.execution_repository import ExecutionRepository
from app.repositories.message_repository import MessageRepository
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.task_analysis_repository import TaskAnalysisRepository
from app.services.task_queue import TaskQueue

logger = get_logger(__name__)


class ChatService:
    """The single entry point for sending a chat message.

    Responsibilities, in order: persist the user message; run the
    Task Analyzer synchronously and persist its result; determine the
    agent AND model to use -- either an explicit manual override from
    the caller (Master Spec Sec. 17, Sec. 22: both manual and
    automatic selection must be supported), or the automatic Agent
    Selection / Model Router decision; persist a pending assistant
    placeholder carrying both decisions; create execution record and
    initial event; enqueue background execution via outbox.

    Task Analyzer failure is BLOCKING (Sec. 20 architecture decision):
    the analyzer is a required prerequisite of the intelligence
    pipeline, not an optional enrichment. A message must never be
    dispatched to background execution based on incomplete analysis --
    this applies even when a manual agent/model override is given,
    since the analysis is still persisted execution metadata, not
    something a manual override should let a caller skip.

    Never talks to Celery directly, and never calls the conversational
    LLM itself -- that happens inside the worker task via BaseAgent.
    """

    def __init__(
        self,
        session: AsyncSession,
        conversation_repository: ConversationRepository,
        message_repository: MessageRepository,
        task_analysis_repository: TaskAnalysisRepository,
        task_analyzer: TaskAnalyzer,
        agent_selector: AgentSelector,
        model_router: ModelRouter,
        task_queue: TaskQueue,
        execution_repository: ExecutionRepository,
        execution_event_repository: ExecutionEventRepository,
        outbox_repository: OutboxRepository,
        quota_service=None,
        agent_catalog=None,
        file_repository=None,
        max_attachments: int = 5,
        org_policy=None,
    ):
        self._session = session
        self._conversations = conversation_repository
        self._messages = message_repository
        self._task_analyses = task_analysis_repository
        self._task_analyzer = task_analyzer
        self._agent_selector = agent_selector
        self._model_router = model_router
        self._task_queue = task_queue
        self._executions = execution_repository
        self._execution_events = execution_event_repository
        self._outbox = outbox_repository
        # Optional collaborators (the route always supplies them):
        # usage quota gate, custom-agent resolution, file attachments.
        self._quota = quota_service
        self._agent_catalog = agent_catalog
        self._files = file_repository
        self._max_attachments = max_attachments
        self._org_policy = org_policy

    async def send_message(
        self,
        conversation_id: int,
        user_id: int,
        content: str,
        preferred_model: str | None = None,
        preferred_agent_id: str | None = None,
        file_ids: list[int] | None = None,
    ) -> Message:
        # Ownership check -- raises NotFoundError if not this user's conversation.
        conversation = await self._conversations.get_owned(conversation_id, user_id)
        if conversation is None:
            from app.core.exceptions import NotFoundError

            raise NotFoundError("Conversation not found")

        # Project configuration: a message that names no agent/model uses the
        # project's defaults. They were valid when saved but are re-checked
        # here (a custom agent may be unusable by this member, a model may
        # have been withdrawn); an invalid default falls back to automatic
        # selection instead of failing the send.
        agent_selection = "manual" if preferred_agent_id is not None else "automatic"
        model_selection = "manual" if preferred_model else "automatic"
        if conversation.project_id is not None and (preferred_agent_id is None or not preferred_model):
            project = await self._session.get(Project, conversation.project_id)
            if project is not None:
                default_agent = project.default_agent_id
                if preferred_agent_id is None and default_agent and (
                    is_known_agent_id(default_agent)
                    or (
                        self._agent_catalog is not None
                        and await self._agent_catalog.is_usable_agent_ref(default_agent, user_id)
                    )
                ):
                    preferred_agent_id = default_agent
                    agent_selection = "project_default"
                default_model = project.default_model
                if not preferred_model and default_model and self._model_router.is_allowed_model(default_model):
                    preferred_model = default_model
                    model_selection = "project_default"

        # Validate the manual agent override eagerly, before any writes --
        # an unknown agent id is a client error, not something to
        # silently fall back from (unlike the worker's own lookup,
        # which DOES fall back, for legacy/removed-id safety on
        # already-persisted rows -- a fresh manual request has no such
        # excuse).
        if preferred_agent_id is not None and not is_known_agent_id(preferred_agent_id):
            # Not a built-in: it may be a custom agent ("custom:<id>") that
            # this user owns or installed. Anything else is a client error.
            usable = self._agent_catalog is not None and await self._agent_catalog.is_usable_agent_ref(
                preferred_agent_id, user_id
            )
            if not usable:
                raise ValidationAppError(f"Unknown agent id: {preferred_agent_id}")

        if preferred_model is not None and not self._model_router.is_allowed_model(preferred_model):
            raise ValidationAppError(f"Model not permitted: {preferred_model}")

        # Attachments: every id must be a file the caller can access
        # (project membership). An id that is unknown or belongs to a
        # project they are not in is rejected the same way.
        attachment_ids = list(dict.fromkeys(file_ids or []))
        if attachment_ids:
            if self._files is None or len(attachment_ids) > self._max_attachments:
                raise ValidationAppError(
                    f"At most {self._max_attachments} files can be attached to a message"
                )
            accessible = await self._files.list_accessible_by_ids(attachment_ids, user_id)
            if len(accessible) != len(attachment_ids):
                raise ValidationAppError("One or more attached files were not found")

        # Usage quota gate, before anything is written or any provider
        # call (the Task Analyzer below is one) is made.
        if self._quota is not None:
            await self._quota.ensure_within_quota(user_id)
        # Organization projects add tenant rules on top of the personal
        # quota: live membership, write access, MFA, agent allowlist and
        # team quotas. A no-op for personal projects.
        if self._org_policy is not None:
            await self._org_policy.ensure_can_chat(
                user_id, conversation.project_id, preferred_agent_id
            )

        user_message = await self._messages.add(
            conversation_id=conversation_id,
            role=MessageRole.user.value,
            content=content,
            status=MessageStatus.completed.value,
        )

        # Task Analyzer runs synchronously here, not inside the Celery
        # worker: Agent Selection and Model Router need the analysis
        # result before enqueueing, not after. BLOCKING: on failure,
        # roll back everything written so far (including the user
        # message) and propagate a controlled error -- no message is
        # ever dispatched to background execution on incomplete analysis.
        try:
            analysis_result = await self._task_analyzer.analyze(content)
        except TaskAnalysisError:
            logger.warning(
                "task_analysis_failed_blocking",
                extra={"conversation_id": conversation_id, "user_id": user_id},
            )
            await self._session.rollback()
            raise

        await self._task_analyses.create(user_message.id, analysis_result)
        if attachment_ids:
            await self._files.attach(user_message.id, attachment_ids)

        # Manual override wins when provided; otherwise automatic
        # Agent Selection / Model Router decides (Sec. 17, Sec. 22).
        agent_default_model = None
        if preferred_agent_id is None:
            selected_agent = self._agent_selector.select(analysis_result)
        elif is_known_agent_id(preferred_agent_id):
            selected_agent = get_agent_by_id(preferred_agent_id)
        else:
            selected_agent = await self._agent_catalog.resolve(preferred_agent_id, user_id)
            # A custom agent may pin a model. It is honoured only while
            # the operator still permits that model.
            pinned = await self._agent_catalog.default_model_for(preferred_agent_id, user_id)
            if pinned and self._model_router.is_allowed_model(pinned):
                agent_default_model = pinned
        if self._org_policy is not None:
            # Raising discards the request's uncommitted writes (the
            # session is closed without commit), exactly like the
            # analysis-failure path above.
            await self._org_policy.ensure_agent_for_project(
                conversation.project_id, selected_agent.id
            )
        # The user's own default (Provider Management) sits below every
        # explicit/project/agent choice and above automatic routing.
        user_default_model = None
        if not preferred_model and not agent_default_model:
            from app.services.provider_settings_service import load_effective_preferences

            user_default_model = (
                await load_effective_preferences(self._session, self._model_router.settings, user_id)
            ).default_model
            if user_default_model:
                model_selection = "user_default"
        selected_model = (
            preferred_model
            or agent_default_model
            or user_default_model
            or self._model_router.select(analysis_result)
        )

        pending_reply = await self._messages.add(
            conversation_id=conversation_id,
            role=MessageRole.assistant.value,
            content="",
            status=MessageStatus.pending.value,
            selected_agent_id=selected_agent.id,
            selected_model=selected_model,
        )

        # Create execution record (execution_id == pending_reply.id)
        await self._executions.create(
            execution_id=pending_reply.id,
            conversation_id=conversation_id,
            user_id=user_id,
            status="pending",
            selected_agent_id=selected_agent.id,
            selected_model=selected_model,
        )

        # Create initial execution_queued event (sequence=1)
        await self._execution_events.add(
            execution_id=pending_reply.id,
            sequence=1,
            event_type="execution_queued",
            payload={
                "execution_id": pending_reply.id,
                "conversation_id": conversation_id,
                "agent_id": selected_agent.id,
                "model": selected_model,
            },
        )

        # Record which agent and model will handle this execution, and
        # whether each was the caller's explicit choice or the automatic
        # Agent Selection / Model Router decision (sequence=2).
        await self._execution_events.add(
            execution_id=pending_reply.id,
            sequence=2,
            event_type="agent_selected",
            payload={
                "execution_id": pending_reply.id,
                "role": "primary",
                "agent_id": selected_agent.id,
                "agent_name": selected_agent.display_name,
                "agent_selection": agent_selection,
                "model": selected_model,
                "model_selection": model_selection,
            },
        )

        # Create outbox record for Celery task dispatch
        await self._outbox.add(
            message_id=pending_reply.id,
            task_type="chat",
            payload={
                "message_id": pending_reply.id,
                "request_id": request_id_var.get(),
            },
        )

        # Commit everything: user message, analysis, pending message, execution, event, outbox
        await self._session.commit()

        # The committed outbox row is the only durable dispatch hand-off;
        # the Celery Beat outbox poller always publishes it eventually.
        # The hint only shortens the wait to the next tick, and never
        # raises: this request still does not depend on the broker.
        await self._task_queue.request_outbox_dispatch()
        return pending_reply

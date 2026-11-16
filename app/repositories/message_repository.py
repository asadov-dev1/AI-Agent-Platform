from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.domain.conversations.models import Message, MessageStatus

logger = get_logger(__name__)


class MessageRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(
        self,
        conversation_id: int,
        role: str,
        content: str,
        status: str,
        selected_agent_id: str | None = None,
        selected_model: str | None = None,
    ) -> Message:
        message = Message(
            conversation_id=conversation_id,
            role=role,
            content=content,
            status=status,
            selected_agent_id=selected_agent_id,
            selected_model=selected_model,
        )
        self._session.add(message)
        await self._session.flush()
        return message

    async def get_by_id(self, message_id: int) -> Message | None:
        return await self._session.get(Message, message_id)

    async def get_fresh(self, message_id: int) -> Message | None:
        """Bypasses the session identity map to force a real DB read.

        Needed when this session may be stale relative to a write made
        by a different session/connection (e.g. a Celery task using
        its own session) -- get_by_id() alone would silently return a
        cached in-memory copy.
        """
        result = await self._session.execute(
            select(Message).where(Message.id == message_id).execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_preceding_user_message(
        self, conversation_id: int, before_id: int
    ) -> Message | None:
        """Finds the user message that triggered a given assistant
        message -- used by the worker to look up the TaskAnalysis
        attached to that user message (Sec. 23-24 Multi-Agent
        Orchestrator needs it to decide whether to orchestrate).

        Relies on user + pending-assistant messages being created
        back-to-back with consecutive ids by ChatService.send_message,
        which holds for the normal single-active-request-per-conversation
        flow this platform currently supports; documented as a known
        limitation for a hypothetical future where multiple concurrent
        in-flight requests interleave within one conversation.
        """
        result = await self._session.execute(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.role == "user",
                Message.id < before_id,
            )
            .order_by(Message.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_recent_completed(self, conversation_id: int, limit: int) -> list[Message]:
        """The newest `limit` completed messages, oldest -> newest.

        The row cap is applied in SQL so a long conversation is never
        loaded whole into worker memory. `limit` is required on purpose.
        """
        result = await self._session.execute(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.status == MessageStatus.completed.value,
            )
            .order_by(Message.id.desc())
            .limit(limit)
        )
        return list(reversed(result.scalars().all()))

    async def list_page(
        self, conversation_id: int, after_id: int = 0, limit: int = 50
    ) -> list[Message]:
        """Keyset pagination: no OFFSET, no unbounded scans."""
        result = await self._session.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id, Message.id > after_id)
            .order_by(Message.id.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def list_newest(self, conversation_id: int, limit: int) -> list[Message]:
        """The newest `limit` messages of a conversation, oldest -> newest."""
        result = await self._session.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.id.desc())
            .limit(limit)
        )
        return list(reversed(result.scalars().all()))

    async def complete_pending(self, message_id: int, content: str) -> bool:
        """Idempotent: only transitions a message that is still pending.

        Returns True if this call performed the transition, False if the
        message had already been completed/failed by a prior execution
        (e.g. a retried Celery task) -- which is what prevents duplicate
        assistant content from a redelivered task.
        """
        result = await self._session.execute(
            update(Message)
            .where(Message.id == message_id, Message.status == MessageStatus.pending.value)
            .values(content=content, status=MessageStatus.completed.value)
        )
        if result.rowcount == 1:
            await self._emit_webhook(message_id, "message.completed")
        return result.rowcount == 1

    async def fail_pending(self, message_id: int, error: str) -> bool:
        result = await self._session.execute(
            update(Message)
            .where(Message.id == message_id, Message.status == MessageStatus.pending.value)
            .values(status=MessageStatus.failed.value, error=error)
        )
        if result.rowcount == 1:
            await self._emit_webhook(message_id, "message.failed")
        return result.rowcount == 1

    async def _emit_webhook(self, message_id: int, event_type: str) -> None:
        """Queues the webhook event in this same transaction, so the event
        exists iff the transition committed. Never lets a webhook problem
        break the message state change."""
        from app.services.webhook_service import emit_message_event

        try:
            async with self._session.begin_nested():
                await emit_message_event(self._session, message_id, event_type)
        except Exception:  # noqa: BLE001
            logger.warning("webhook_emit_failed", extra={"message_id": message_id})

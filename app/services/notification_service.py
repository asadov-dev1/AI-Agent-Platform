"""Creates user notifications.

``notify`` adds a row to the caller's transaction, so a notification
about a state change commits together with that change -- a user is
never told about something that then rolled back.
"""
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.event_payload_sanitizer import sanitize_text
from app.core.logging import get_logger
from app.core.webhook_events import EVENT_TYPES
from app.domain.notifications.models import Notification
from app.repositories.notification_repository import NotificationRepository
from app.services.webhook_service import emit_event

logger = get_logger(__name__)

_MAX_BODY_CHARS = 1000


class NotificationService:
    def __init__(self, session: AsyncSession):
        self._session = session
        self._repo = NotificationRepository(session)

    async def notify(
        self,
        user_id: int,
        *,
        kind: str,
        title: str,
        body: str = "",
        resource_type: str | None = None,
        resource_id: int | None = None,
    ) -> Notification:
        notification = await self._repo.add(
            user_id=user_id,
            kind=kind[:48],
            title=title[:200],
            # Bodies may quote an error message; scrub credential-shaped text.
            body=(sanitize_text(body) or "")[:_MAX_BODY_CHARS],
            resource_type=resource_type,
            resource_id=resource_id,
        )
        await self._emit_webhook(user_id, kind, title, body, resource_type, resource_id)
        return notification

    async def _emit_webhook(self, user_id, kind, title, body, resource_type, resource_id) -> None:
        """Notification kinds double as webhook event types. Emitted in the
        same transaction; a webhook problem never blocks the notification."""
        if kind not in EVENT_TYPES:
            return
        try:
            async with self._session.begin_nested():
                await emit_event(
                    self._session, user_id, kind,
                    {"title": title[:200], "body": (sanitize_text(body) or "")[:_MAX_BODY_CHARS],
                     "resource_type": resource_type, "resource_id": resource_id},
                )
        except Exception:  # noqa: BLE001
            logger.warning("webhook_emit_failed", extra={"kind": kind})

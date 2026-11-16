"""Creates user notifications.

``notify`` adds a row to the caller's transaction, so a notification
about a state change commits together with that change -- a user is
never told about something that then rolled back.
"""
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.event_payload_sanitizer import sanitize_text
from app.domain.notifications.models import Notification
from app.repositories.notification_repository import NotificationRepository

_MAX_BODY_CHARS = 1000


class NotificationService:
    def __init__(self, session: AsyncSession):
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
        return await self._repo.add(
            user_id=user_id,
            kind=kind[:48],
            title=title[:200],
            # Bodies may quote an error message; scrub credential-shaped text.
            body=(sanitize_text(body) or "")[:_MAX_BODY_CHARS],
            resource_type=resource_type,
            resource_id=resource_id,
        )

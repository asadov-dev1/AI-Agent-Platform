from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.notifications.models import Notification
from app.services.push_service import schedule_after_commit


class NotificationRepository:
    """All reads and writes are scoped to the owning user."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(self, **fields) -> Notification:
        notification = Notification(**fields)
        self._session.add(notification)
        await self._session.flush()
        schedule_after_commit(
            self._session,
            notification.user_id,
            notification.title,
            notification.body,
            f"/notifications#{notification.id}",
        )
        return notification

    async def list_page(
        self, user_id: int, *, before_id: int | None, limit: int, unread_only: bool = False
    ) -> list[Notification]:
        statement = select(Notification).where(Notification.user_id == user_id)
        if before_id is not None:
            statement = statement.where(Notification.id < before_id)
        if unread_only:
            statement = statement.where(Notification.read_at.is_(None))
        result = await self._session.execute(
            statement.order_by(Notification.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def list_after(self, user_id: int, after_id: int, limit: int) -> list[Notification]:
        result = await self._session.execute(
            select(Notification)
            .where(Notification.user_id == user_id, Notification.id > after_id)
            .order_by(Notification.id)
            .limit(limit)
        )
        return list(result.scalars().all())

    async def latest_id(self, user_id: int) -> int:
        result = await self._session.execute(
            select(func.coalesce(func.max(Notification.id), 0)).where(
                Notification.user_id == user_id
            )
        )
        return int(result.scalar_one())

    async def unread_count(self, user_id: int) -> int:
        result = await self._session.execute(
            select(func.count(Notification.id)).where(
                Notification.user_id == user_id, Notification.read_at.is_(None)
            )
        )
        return int(result.scalar_one())

    async def mark_read(self, user_id: int, notification_id: int | None = None) -> int:
        """Marks one (or, with no id, all) of the user's unread
        notifications read. Returns how many changed."""
        statement = update(Notification).where(
            Notification.user_id == user_id, Notification.read_at.is_(None)
        )
        if notification_id is not None:
            statement = statement.where(Notification.id == notification_id)
        result = await self._session.execute(statement.values(read_at=func.now()))
        return result.rowcount

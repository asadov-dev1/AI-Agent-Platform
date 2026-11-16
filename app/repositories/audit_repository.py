from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.audit.models import AuditLog


class AuditLogRepository:
    """Append and read. There is intentionally no update or delete."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(self, **fields) -> AuditLog:
        entry = AuditLog(**fields)
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def list_page(
        self,
        *,
        before_id: int | None = None,
        limit: int = 50,
        actor_user_id: int | None = None,
        action: str | None = None,
        outcome: str | None = None,
        since: datetime | None = None,
    ) -> list[AuditLog]:
        statement = select(AuditLog)
        if before_id is not None:
            statement = statement.where(AuditLog.id < before_id)
        if actor_user_id is not None:
            statement = statement.where(AuditLog.actor_user_id == actor_user_id)
        if action is not None:
            statement = statement.where(AuditLog.action == action)
        if outcome is not None:
            statement = statement.where(AuditLog.outcome == outcome)
        if since is not None:
            statement = statement.where(AuditLog.created_at >= since)
        result = await self._session.execute(
            statement.order_by(AuditLog.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

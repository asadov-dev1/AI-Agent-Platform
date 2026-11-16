from datetime import datetime
from decimal import Decimal

from sqlalchemy import Numeric, cast, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.conversations.models import Execution
from app.domain.quotas.models import UserQuota
from app.domain.usages.models import UsageRecord


class QuotaRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def get(self, user_id: int) -> UserQuota | None:
        return await self._session.get(UserQuota, user_id)

    async def upsert(self, user_id: int, updated_by: int | None, **limits) -> UserQuota:
        statement = (
            pg_insert(UserQuota)
            .values(user_id=user_id, updated_by=updated_by, **limits)
            .on_conflict_do_update(
                index_elements=["user_id"],
                set_={**limits, "updated_by": updated_by, "updated_at": func.now()},
            )
        )
        await self._session.execute(statement)
        await self._session.flush()
        quota = await self._session.get(UserQuota, user_id, populate_existing=True)
        return quota

    async def delete(self, user_id: int) -> None:
        quota = await self.get(user_id)
        if quota is not None:
            await self._session.delete(quota)
            await self._session.flush()

    async def usage_since(self, user_id: int, since: datetime) -> tuple[int, Decimal]:
        """(total tokens, total cost USD) recorded for the user since ``since``."""
        result = await self._session.execute(
            select(
                func.coalesce(func.sum(UsageRecord.total_tokens), 0),
                func.coalesce(func.sum(cast(UsageRecord.cost_usd, Numeric(18, 6))), 0),
            ).where(UsageRecord.user_id == user_id, UsageRecord.created_at >= since)
        )
        tokens, cost = result.one()
        return int(tokens), Decimal(cost)

    async def messages_since(self, user_id: int, since: datetime) -> int:
        """Chat executions the user started since ``since`` (every sent
        message creates exactly one execution, whatever its outcome)."""
        result = await self._session.execute(
            select(func.count(Execution.id)).where(
                Execution.user_id == user_id, Execution.created_at >= since
            )
        )
        return int(result.scalar_one())

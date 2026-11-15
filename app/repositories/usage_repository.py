from decimal import Decimal

from sqlalchemy import Numeric, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from app.domain.usages.models import UsageRecord

# cost_usd is stored as a decimal string (String(32)) to avoid binary
# floating-point drift. Aggregating it requires an explicit SQL CAST to a
# fixed-point NUMERIC; summing the text column directly is a type error in
# PostgreSQL, and a Python ``float`` is not a SQLAlchemy type.
_COST_NUMERIC = Numeric(18, 6)


def summary_statement(user_id: int) -> Select:
    """The per-user usage aggregate. Module-level so its SQL can be
    compiled and checked without a database connection."""
    return select(
        func.count(UsageRecord.id).label("total_messages"),
        func.coalesce(func.sum(UsageRecord.total_tokens), 0).label("total_tokens"),
        func.coalesce(
            func.sum(cast(UsageRecord.cost_usd, _COST_NUMERIC)), 0
        ).label("total_cost_usd"),
    ).where(UsageRecord.user_id == user_id)


class UsageRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(
        self,
        user_id: int,
        conversation_id: int | None,
        message_id: int | None,
        model_id: str,
        agent_id: str | None,
        input_tokens: int,
        output_tokens: int,
        total_tokens: int,
        cost_usd: str,
        metadata: dict | None = None,
    ) -> UsageRecord:
        usage = UsageRecord(
            user_id=user_id,
            conversation_id=conversation_id,
            message_id=message_id,
            model_id=model_id,
            agent_id=agent_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            cost_usd=cost_usd,
            record_metadata=metadata or {},
        )
        self._session.add(usage)
        await self._session.flush()
        return usage

    async def get_by_user(
        self, user_id: int, before_id: int | None = None, limit: int = 50
    ) -> list[UsageRecord]:
        statement = select(UsageRecord).where(UsageRecord.user_id == user_id)
        if before_id is not None:
            statement = statement.where(UsageRecord.id < before_id)
        statement = statement.order_by(UsageRecord.id.desc()).limit(limit)
        result = await self._session.execute(statement)
        return list(result.scalars().all())

    async def get_summary_by_user(self, user_id: int) -> dict:
        result = await self._session.execute(summary_statement(user_id))
        row = result.one()
        total_cost = Decimal(row.total_cost_usd) if row.total_cost_usd is not None else Decimal(0)
        return {
            "total_messages": int(row.total_messages or 0),
            "total_tokens": int(row.total_tokens or 0),
            # Same textual shape as the stored per-row value.
            "total_cost_usd": f"{total_cost:.6f}",
        }

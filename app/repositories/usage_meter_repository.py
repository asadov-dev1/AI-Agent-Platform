from datetime import datetime
from decimal import Decimal

from sqlalchemy import Numeric, cast, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.billing.models import UsageMeterEvent
from app.domain.conversations.models import Execution
from app.domain.files.models import ProjectFile
from app.domain.organizations.models import OrganizationMember
from app.domain.sandbox.models import Sandbox
from app.domain.usages.models import UsageRecord


class UsageMeterRepository:
    """Reads the EXISTING durable sources (usage_records, executions,
    sandboxes, project_files) plus the meter ledger for what they lack."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def record(self, *, meter: str, quantity: Decimal, idempotency_key: str, user_id: int | None,
                     organization_id: int | None, resource_type: str | None, resource_id: str | None,
                     metadata: dict, occurred_at: datetime | None, accumulate: bool) -> bool:
        """True when new quantity was recorded. Duplicate key: no-op, or
        (accumulate) the quantity is added to the existing row."""
        values = dict(meter=meter, quantity=quantity, idempotency_key=idempotency_key[:160], user_id=user_id,
                      organization_id=organization_id, resource_type=resource_type, resource_id=resource_id,
                      event_metadata=metadata)
        if occurred_at is not None:
            values["occurred_at"] = occurred_at
        stmt = pg_insert(UsageMeterEvent).values(**values)
        if accumulate:
            stmt = stmt.on_conflict_do_update(
                index_elements=["idempotency_key"],
                set_={"quantity": UsageMeterEvent.quantity + stmt.excluded.quantity},
            )
        else:
            stmt = stmt.on_conflict_do_nothing()
        result = await self._session.execute(stmt.returning(UsageMeterEvent.id))
        return result.first() is not None

    async def ledger_total(self, meter: str, since: datetime, *, user_id: int | None = None,
                           user_ids: list[int] | None = None) -> Decimal:
        stmt = select(func.coalesce(func.sum(UsageMeterEvent.quantity), 0)).where(
            UsageMeterEvent.meter == meter, UsageMeterEvent.occurred_at >= since)
        if user_id is not None:
            stmt = stmt.where(UsageMeterEvent.user_id == user_id)
        if user_ids is not None:
            stmt = stmt.where(UsageMeterEvent.user_id.in_(user_ids))
        return Decimal((await self._session.execute(stmt)).scalar_one())

    async def sandbox_seconds(self, since: datetime, *, user_id: int) -> Decimal:
        seconds = func.extract("epoch", Sandbox.completed_at - Sandbox.started_at)
        stmt = select(func.coalesce(func.sum(seconds), 0)).where(
            Sandbox.user_id == user_id, Sandbox.started_at >= since,
            Sandbox.started_at.is_not(None), Sandbox.completed_at.is_not(None))
        return Decimal((await self._session.execute(stmt)).scalar_one())

    async def storage_bytes(self, *, user_id: int) -> int:
        return int((await self._session.execute(
            select(func.coalesce(func.sum(ProjectFile.size_bytes), 0)).where(ProjectFile.user_id == user_id)
        )).scalar_one())

    async def agent_runs(self, since: datetime, *, user_id: int) -> int:
        return int((await self._session.execute(
            select(func.count(Execution.id)).where(Execution.user_id == user_id, Execution.created_at >= since)
        )).scalar_one())

    async def llm_usage(self, since: datetime, *, user_id: int) -> tuple[int, Decimal]:
        tokens, cost = (await self._session.execute(select(
            func.coalesce(func.sum(UsageRecord.total_tokens), 0),
            func.coalesce(func.sum(cast(UsageRecord.cost_usd, Numeric(18, 6))), 0),
        ).where(UsageRecord.user_id == user_id, UsageRecord.created_at >= since))).one()
        return int(tokens), Decimal(cost)

    async def member_ids(self, org_id: int) -> list[int]:
        return list((await self._session.execute(
            select(OrganizationMember.user_id).where(OrganizationMember.organization_id == org_id)
        )).scalars().all())

    async def org_ids_of_user(self, user_id: int) -> list[int]:
        return list((await self._session.execute(
            select(OrganizationMember.organization_id).where(OrganizationMember.user_id == user_id)
        )).scalars().all())

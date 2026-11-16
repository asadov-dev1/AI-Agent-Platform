from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.approvals.models import ApprovalStatus, ToolApproval


class ApprovalRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(self, **fields) -> ToolApproval:
        approval = ToolApproval(**fields)
        self._session.add(approval)
        await self._session.flush()
        return approval

    async def get_status(self, approval_id: int) -> tuple[str, str | None] | None:
        result = await self._session.execute(
            select(ToolApproval.status, ToolApproval.reason).where(ToolApproval.id == approval_id)
        )
        row = result.one_or_none()
        return None if row is None else (row[0], row[1])

    async def get_owned(self, approval_id: int, user_id: int) -> ToolApproval | None:
        result = await self._session.execute(
            select(ToolApproval)
            .where(ToolApproval.id == approval_id, ToolApproval.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def list_page(
        self, user_id: int, *, status: str | None, before_id: int | None, limit: int
    ) -> list[ToolApproval]:
        statement = select(ToolApproval).where(ToolApproval.user_id == user_id)
        if status is not None:
            statement = statement.where(ToolApproval.status == status)
        if before_id is not None:
            statement = statement.where(ToolApproval.id < before_id)
        result = await self._session.execute(
            statement.order_by(ToolApproval.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def decide(
        self, approval_id: int, user_id: int, status: str, reason: str | None
    ) -> bool:
        """pending -> approved/rejected, exactly once, by the owner, and
        only while the request has not expired (database clock)."""
        result = await self._session.execute(
            update(ToolApproval)
            .where(
                ToolApproval.id == approval_id,
                ToolApproval.user_id == user_id,
                ToolApproval.status == ApprovalStatus.pending.value,
                ToolApproval.expires_at > func.now(),
            )
            .values(status=status, reason=reason, decided_at=func.now())
        )
        return result.rowcount == 1

    async def expire(self, approval_id: int) -> bool:
        result = await self._session.execute(
            update(ToolApproval)
            .where(
                ToolApproval.id == approval_id,
                ToolApproval.status == ApprovalStatus.pending.value,
            )
            .values(status=ApprovalStatus.expired.value, decided_at=func.now())
        )
        return result.rowcount == 1

    async def expire_for_execution(self, execution_id: int) -> int:
        result = await self._session.execute(
            update(ToolApproval)
            .where(
                ToolApproval.execution_id == execution_id,
                ToolApproval.status == ApprovalStatus.pending.value,
            )
            .values(status=ApprovalStatus.expired.value, decided_at=func.now())
        )
        return result.rowcount

    async def expire_for_workflow_run(self, run_id: int) -> int:
        """Closes every still-pending request of a run (cancelled, ended,
        or resumed by a new attempt), so none lingers as decidable."""
        result = await self._session.execute(
            update(ToolApproval)
            .where(
                ToolApproval.workflow_run_id == run_id,
                ToolApproval.status == ApprovalStatus.pending.value,
            )
            .values(status=ApprovalStatus.expired.value, decided_at=func.now())
        )
        return result.rowcount

    async def count_for_workflow_run(self, run_id: int) -> int:
        result = await self._session.execute(
            select(func.count(ToolApproval.id)).where(ToolApproval.workflow_run_id == run_id)
        )
        return int(result.scalar_one())

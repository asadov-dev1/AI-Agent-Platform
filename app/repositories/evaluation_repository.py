from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.evaluations.models import EvaluationRun, EvaluationSuite

_OPEN = ("queued", "running")
_TERMINAL = ("completed", "failed", "cancelled")


class EvaluationRepository:
    """Suites and runs are private to their owner."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def add_suite(self, **fields) -> EvaluationSuite:
        suite = EvaluationSuite(**fields)
        self._session.add(suite)
        await self._session.flush()
        return suite

    async def get_suite_owned(self, suite_id: int, owner_id: int) -> EvaluationSuite | None:
        result = await self._session.execute(
            select(EvaluationSuite)
            .where(EvaluationSuite.id == suite_id, EvaluationSuite.owner_id == owner_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def count_suites(self, owner_id: int) -> int:
        result = await self._session.execute(
            select(func.count(EvaluationSuite.id)).where(EvaluationSuite.owner_id == owner_id)
        )
        return int(result.scalar_one())

    async def list_suites(self, owner_id: int) -> list[EvaluationSuite]:
        result = await self._session.execute(
            select(EvaluationSuite)
            .where(EvaluationSuite.owner_id == owner_id)
            .order_by(EvaluationSuite.id.desc())
        )
        return list(result.scalars().all())

    async def delete_suite(self, suite: EvaluationSuite) -> None:
        await self._session.delete(suite)
        await self._session.flush()

    async def add_run(self, **fields) -> EvaluationRun:
        run = EvaluationRun(**fields)
        self._session.add(run)
        await self._session.flush()
        return run

    async def get_run(self, run_id: int) -> EvaluationRun | None:
        result = await self._session.execute(
            select(EvaluationRun)
            .where(EvaluationRun.id == run_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_run_owned(self, run_id: int, user_id: int) -> EvaluationRun | None:
        result = await self._session.execute(
            select(EvaluationRun)
            .where(EvaluationRun.id == run_id, EvaluationRun.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def list_runs(
        self, user_id: int, suite_id: int | None, before_id: int | None, limit: int
    ) -> list[EvaluationRun]:
        statement = select(EvaluationRun).where(EvaluationRun.user_id == user_id)
        if suite_id is not None:
            statement = statement.where(EvaluationRun.suite_id == suite_id)
        if before_id is not None:
            statement = statement.where(EvaluationRun.id < before_id)
        result = await self._session.execute(
            statement.order_by(EvaluationRun.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def count_open_runs(self, user_id: int) -> int:
        result = await self._session.execute(
            select(func.count(EvaluationRun.id)).where(
                EvaluationRun.user_id == user_id, EvaluationRun.status.in_(_OPEN)
            )
        )
        return int(result.scalar_one())

    async def completed_runs(self, suite_id: int, user_id: int) -> list[EvaluationRun]:
        result = await self._session.execute(
            select(EvaluationRun)
            .where(
                EvaluationRun.suite_id == suite_id,
                EvaluationRun.user_id == user_id,
                EvaluationRun.status == "completed",
                EvaluationRun.score.is_not(None),
            )
            .order_by(EvaluationRun.score.desc(), EvaluationRun.id.desc())
            .limit(500)
        )
        return list(result.scalars().all())

    async def transition(
        self, run_id: int, status: str, *, expected: tuple[str, ...], **values
    ) -> bool:
        if status == "running":
            values.setdefault("started_at", func.now())
        if status in _TERMINAL:
            values.setdefault("completed_at", func.now())
        result = await self._session.execute(
            update(EvaluationRun)
            .where(EvaluationRun.id == run_id, EvaluationRun.status.in_(expected))
            .values(status=status, **values)
        )
        return result.rowcount == 1

    async def save_progress(self, run_id: int, results: list, total_tokens: int) -> None:
        await self._session.execute(
            update(EvaluationRun)
            .where(EvaluationRun.id == run_id, EvaluationRun.status == "running")
            .values(results=results, total_tokens=total_tokens)
        )

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.workflows.models import OPEN_RUN_STATUSES, RunStatus, Workflow, WorkflowRun


class WorkflowRepository:
    """Workflows and runs are private to their owner."""

    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(self, **fields) -> Workflow:
        workflow = Workflow(**fields)
        self._session.add(workflow)
        await self._session.flush()
        return workflow

    async def get_owned(self, workflow_id: int, owner_id: int) -> Workflow | None:
        result = await self._session.execute(
            select(Workflow)
            .where(Workflow.id == workflow_id, Workflow.owner_id == owner_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def count_owned(self, owner_id: int) -> int:
        result = await self._session.execute(
            select(func.count(Workflow.id)).where(Workflow.owner_id == owner_id)
        )
        return int(result.scalar_one())

    async def list_owned(self, owner_id: int, before_id: int | None, limit: int) -> list[Workflow]:
        statement = select(Workflow).where(Workflow.owner_id == owner_id)
        if before_id is not None:
            statement = statement.where(Workflow.id < before_id)
        result = await self._session.execute(statement.order_by(Workflow.id.desc()).limit(limit))
        return list(result.scalars().all())

    async def delete(self, workflow: Workflow) -> None:
        await self._session.delete(workflow)
        await self._session.flush()

    async def lock_due(self, limit: int) -> list[Workflow]:
        """Enabled workflows whose schedule is due, locked SKIP LOCKED so
        two scheduler ticks can never start the same run twice."""
        result = await self._session.execute(
            select(Workflow)
            .where(
                Workflow.is_enabled.is_(True),
                Workflow.next_run_at.is_not(None),
                Workflow.next_run_at <= func.now(),
            )
            .order_by(Workflow.next_run_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(result.scalars().all())

    async def advance_schedule(self, workflow_id: int, interval_minutes: int) -> None:
        await self._session.execute(
            update(Workflow)
            .where(Workflow.id == workflow_id)
            .values(
                next_run_at=func.now() + text(f"interval '{int(interval_minutes)} minutes'"),
                updated_at=Workflow.updated_at,
            )
        )

    # --- runs ---------------------------------------------------------------

    async def add_run(self, **fields) -> WorkflowRun:
        run = WorkflowRun(**fields)
        self._session.add(run)
        await self._session.flush()
        return run

    async def get_run(self, run_id: int) -> WorkflowRun | None:
        result = await self._session.execute(
            select(WorkflowRun)
            .where(WorkflowRun.id == run_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_run_owned(self, run_id: int, user_id: int) -> WorkflowRun | None:
        result = await self._session.execute(
            select(WorkflowRun)
            .where(WorkflowRun.id == run_id, WorkflowRun.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def list_runs(
        self,
        user_id: int,
        workflow_id: int | None,
        before_id: int | None,
        limit: int,
        trigger: str | None = None,
    ) -> list[WorkflowRun]:
        statement = select(WorkflowRun).where(WorkflowRun.user_id == user_id)
        if trigger is not None:
            statement = statement.where(WorkflowRun.trigger == trigger)
        if workflow_id is not None:
            statement = statement.where(WorkflowRun.workflow_id == workflow_id)
        if before_id is not None:
            statement = statement.where(WorkflowRun.id < before_id)
        result = await self._session.execute(
            statement.order_by(WorkflowRun.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def has_open_run(self, workflow_id: int) -> bool:
        result = await self._session.execute(
            select(WorkflowRun.id)
            .where(
                WorkflowRun.workflow_id == workflow_id,
                WorkflowRun.status.in_(OPEN_RUN_STATUSES),
            )
            .limit(1)
        )
        return result.first() is not None

    async def transition(
        self, run_id: int, status: str, *, expected: tuple[str, ...], **values
    ) -> bool:
        """Status-guarded update: only applies while the run is in one of
        ``expected``, so a cancelled run is never overwritten."""
        if status == RunStatus.running.value:
            values.setdefault("started_at", func.now())
        if status in (RunStatus.completed.value, RunStatus.failed.value, RunStatus.cancelled.value):
            values.setdefault("completed_at", func.now())
        result = await self._session.execute(
            update(WorkflowRun)
            .where(WorkflowRun.id == run_id, WorkflowRun.status.in_(expected))
            .values(status=status, **values)
        )
        return result.rowcount == 1

    async def save_progress(
        self,
        run_id: int,
        step_results: list,
        total_tokens: int,
        decisions: list | None = None,
    ) -> None:
        values: dict = {"step_results": step_results, "total_tokens": total_tokens}
        if decisions is not None:
            values["decisions"] = decisions
        await self._session.execute(
            update(WorkflowRun)
            .where(WorkflowRun.id == run_id, WorkflowRun.status == RunStatus.running.value)
            .values(**values)
        )

    async def count_open_goal_runs(self, user_id: int) -> int:
        result = await self._session.execute(
            select(func.count(WorkflowRun.id)).where(
                WorkflowRun.user_id == user_id,
                WorkflowRun.trigger == "goal",
                WorkflowRun.status.in_(OPEN_RUN_STATUSES),
            )
        )
        return int(result.scalar_one())

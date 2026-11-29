from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.workflows.models import OPEN_RUN_STATUSES, RunStatus, Workflow, WorkflowRun

_TERMINAL = (RunStatus.completed.value, RunStatus.failed.value, RunStatus.cancelled.value)
_PARKED = (RunStatus.planned.value, RunStatus.paused.value)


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

    async def list_templates(self, owner_id: int) -> list[Workflow]:
        result = await self._session.execute(
            select(Workflow)
            .where(Workflow.owner_id == owner_id, Workflow.is_template.is_(True))
            .order_by(Workflow.id.desc())
            .limit(100)
        )
        return list(result.scalars().all())

    async def get_by_webhook_hash(self, secret_hash: str) -> Workflow | None:
        result = await self._session.execute(
            select(Workflow).where(Workflow.webhook_secret_hash == secret_hash)
        )
        return result.scalar_one_or_none()

    async def list_by_event(self, owner_id: int, event: str) -> list[Workflow]:
        result = await self._session.execute(
            select(Workflow).where(
                Workflow.owner_id == owner_id,
                Workflow.trigger_event == event,
                Workflow.is_enabled.is_(True),
                Workflow.is_template.is_(False),
            ).limit(20)
        )
        return list(result.scalars().all())

    async def list_chained(self, source_id: int, outcome: str) -> list[Workflow]:
        result = await self._session.execute(
            select(Workflow).where(
                Workflow.chain_source_id == source_id,
                Workflow.is_enabled.is_(True),
                Workflow.is_template.is_(False),
                Workflow.chain_on.in_((outcome, "any")),
            ).limit(20)
        )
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
        self,
        run_id: int,
        status: str,
        *,
        expected: tuple[str, ...],
        attempt: int | None = None,
        **values,
    ) -> bool:
        """Status-guarded update: only applies while the run is in one of
        ``expected``, so a cancelled run is never overwritten. ``attempt``
        (a worker's fencing token) additionally requires the run to still
        belong to that attempt: a superseded worker changes nothing."""
        if status == RunStatus.running.value:
            values.setdefault("started_at", func.now())
        if status in _TERMINAL:
            values.setdefault("completed_at", func.now())
        if status in _PARKED:
            values.setdefault("pause_requested", False)
        conditions = [WorkflowRun.id == run_id, WorkflowRun.status.in_(expected)]
        if attempt is not None:
            conditions.append(WorkflowRun.attempt == attempt)
        result = await self._session.execute(
            update(WorkflowRun).where(*conditions).values(status=status, **values)
        )
        return result.rowcount == 1

    async def requeue(
        self, run_id: int, *, expected: tuple[str, ...], job_id: int, **values
    ) -> int | None:
        """Parked/failed -> queued under a NEW attempt number (the fencing
        token, returned) in one guarded update. None if the run was not in
        ``expected``."""
        result = await self._session.execute(
            update(WorkflowRun)
            .where(WorkflowRun.id == run_id, WorkflowRun.status.in_(expected))
            .values(
                status=RunStatus.queued.value,
                attempt=WorkflowRun.attempt + 1,
                job_id=job_id,
                pause_requested=False,
                error=None,
                completed_at=None,
                **values,
            )
            .returning(WorkflowRun.attempt)
        )
        row = result.first()
        return None if row is None else int(row[0])

    async def take_over(self, run_id: int, *, attempt: int, job_id: int) -> int | None:
        """Crash recovery of a run left ``running``: the recovering worker
        claims it under a NEW fencing token (returned) in one guarded
        update, and the job's payload is moved to that token in the same
        transaction. Whoever held the old token -- a slow-but-alive worker
        the reaper gave up on, or a duplicate delivery -- is fenced out of
        every later write, and a further recovery of the same job carries
        the new token. None: the run is no longer ``running`` under
        ``attempt`` (another worker took it over first, or it ended)."""
        from app.domain.jobs.models import BackgroundJob

        result = await self._session.execute(
            update(WorkflowRun)
            .where(
                WorkflowRun.id == run_id,
                WorkflowRun.status == RunStatus.running.value,
                WorkflowRun.attempt == attempt,
            )
            .values(attempt=WorkflowRun.attempt + 1, job_id=job_id)
            .returning(WorkflowRun.attempt)
        )
        row = result.first()
        if row is None:
            return None
        new_attempt = int(row[0])
        await self._session.execute(
            update(BackgroundJob)
            .where(BackgroundJob.id == job_id)
            .values(payload=BackgroundJob.payload.op("||")(func.jsonb_build_object("attempt", new_attempt)))
        )
        return new_attempt

    async def request_pause(self, run_id: int) -> bool:
        result = await self._session.execute(
            update(WorkflowRun)
            .where(WorkflowRun.id == run_id, WorkflowRun.status == RunStatus.running.value)
            .values(pause_requested=True)
        )
        return result.rowcount == 1

    async def control_state(self, run_id: int) -> tuple[str, int, bool] | None:
        """(status, attempt, pause_requested) read fresh from the database:
        how a worker learns it was cancelled, superseded or asked to pause."""
        result = await self._session.execute(
            select(WorkflowRun.status, WorkflowRun.attempt, WorkflowRun.pause_requested).where(
                WorkflowRun.id == run_id
            )
        )
        row = result.one_or_none()
        return None if row is None else (row[0], int(row[1]), bool(row[2]))

    async def save_progress(
        self,
        run_id: int,
        step_results: list,
        total_tokens: int,
        decisions: list | None = None,
        *,
        attempt: int | None = None,
        cost_usd: str | None = None,
    ) -> None:
        values: dict = {"step_results": step_results, "total_tokens": total_tokens}
        if decisions is not None:
            values["decisions"] = decisions
        if cost_usd is not None:
            values["cost_usd"] = cost_usd
        conditions = [WorkflowRun.id == run_id, WorkflowRun.status == RunStatus.running.value]
        if attempt is not None:
            conditions.append(WorkflowRun.attempt == attempt)
        await self._session.execute(update(WorkflowRun).where(*conditions).values(**values))

    async def save_definition(
        self, run_id: int, definition: dict, *, expected: tuple[str, ...], attempt: int | None = None
    ) -> bool:
        conditions = [WorkflowRun.id == run_id, WorkflowRun.status.in_(expected)]
        if attempt is not None:
            conditions.append(WorkflowRun.attempt == attempt)
        result = await self._session.execute(
            update(WorkflowRun).where(*conditions).values(definition=definition)
        )
        return result.rowcount == 1

    async def count_live_goal_runs(self, user_id: int) -> int:
        from app.domain.workflows.models import LIVE_RUN_STATUSES

        result = await self._session.execute(
            select(func.count(WorkflowRun.id)).where(
                WorkflowRun.user_id == user_id,
                WorkflowRun.trigger == "goal",
                WorkflowRun.status.in_(LIVE_RUN_STATUSES),
            )
        )
        return int(result.scalar_one())

    async def count_open_goal_runs(self, user_id: int) -> int:
        result = await self._session.execute(
            select(func.count(WorkflowRun.id)).where(
                WorkflowRun.user_id == user_id,
                WorkflowRun.trigger == "goal",
                WorkflowRun.status.in_(OPEN_RUN_STATUSES),
            )
        )
        return int(result.scalar_one())

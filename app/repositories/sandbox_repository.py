from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.sandbox.models import Sandbox, SandboxEvent, SandboxStatus

# Terminal statuses (completed, failed, timed_out, terminated) are final.
# Every transition below is a single guarded UPDATE that only matches a
# row still in one of these non-terminal statuses, so whichever writer
# commits first wins and a later one becomes a no-op (it returns False and
# must not append its event). In particular a user termination can never
# be overwritten by a failure, timeout or reaper transition.
_IN_FLIGHT = (SandboxStatus.starting.value, SandboxStatus.running.value)
_NOT_TERMINAL = (SandboxStatus.queued.value, *_IN_FLIGHT)


class SandboxRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def create(
        self,
        project_id: int,
        user_id: int,
        runtime: str,
        command: str,
        files: dict,
        environment: dict,
        conversation_id: int | None = None,
        cpu_limit: float | None = None,
        memory_limit_mb: int | None = None,
        timeout_seconds: int = 30,
        max_output_bytes: int = 1024 * 1024,
    ) -> Sandbox:
        sandbox = Sandbox(
            project_id=project_id,
            user_id=user_id,
            runtime=runtime,
            command=command,
            files=files,
            environment=environment,
            conversation_id=conversation_id,
            cpu_limit=cpu_limit,
            memory_limit_mb=memory_limit_mb,
            timeout_seconds=timeout_seconds,
            max_output_bytes=max_output_bytes,
        )
        self._session.add(sandbox)
        await self._session.flush()
        return sandbox

    async def get_by_id(self, sandbox_id: int) -> Sandbox | None:
        return await self._session.get(Sandbox, sandbox_id)

    async def get_fresh(self, sandbox_id: int) -> Sandbox | None:
        result = await self._session.execute(
            select(Sandbox).where(Sandbox.id == sandbox_id).execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_by_user_and_id(self, sandbox_id: int, user_id: int) -> Sandbox | None:
        result = await self._session.execute(
            select(Sandbox).where(Sandbox.id == sandbox_id, Sandbox.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def list_for_user(
        self, user_id: int, before_id: int | None, limit: int
    ) -> list[Sandbox]:
        statement = select(Sandbox).where(Sandbox.user_id == user_id)
        if before_id is not None:
            statement = statement.where(Sandbox.id < before_id)
        result = await self._session.execute(
            statement.order_by(Sandbox.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def list_for_project(
        self, project_id: int, user_id: int, before_id: int | None, limit: int
    ) -> list[Sandbox]:
        from app.domain.workspaces.models import ProjectMember

        statement = (
            select(Sandbox)
            .join(ProjectMember, Sandbox.project_id == ProjectMember.project_id)
            .where(
                Sandbox.project_id == project_id,
                ProjectMember.user_id == user_id,
            )
        )
        if before_id is not None:
            statement = statement.where(Sandbox.id < before_id)
        result = await self._session.execute(
            statement.order_by(Sandbox.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def get_status(self, sandbox_id: int) -> str | None:
        """Current committed status, bypassing the identity map."""
        result = await self._session.execute(
            select(Sandbox.status).where(Sandbox.id == sandbox_id)
        )
        return result.scalar_one_or_none()

    async def mark_running(self, sandbox_id: int) -> bool:
        """'starting' -> 'running'. Fails if the row was terminated (or
        otherwise finalised) after it was claimed."""
        result = await self._session.execute(
            update(Sandbox)
            .where(
                Sandbox.id == sandbox_id,
                Sandbox.status == SandboxStatus.starting.value,
            )
            .values(status=SandboxStatus.running.value)
        )
        return result.rowcount == 1

    async def claim_starting(self, sandbox_id: int, started_at: datetime) -> bool:
        """Atomically claim a sandbox for starting by setting status to starting.
        Only succeeds if current status is 'queued'."""
        result = await self._session.execute(
            update(Sandbox)
            .where(Sandbox.id == sandbox_id, Sandbox.status == SandboxStatus.queued.value)
            .values(status=SandboxStatus.starting.value, started_at=started_at)
        )
        return result.rowcount == 1

    async def complete_sandbox(
        self,
        sandbox_id: int,
        completed_at: datetime,
        exit_code: int,
        stdout: str,
        stderr: str,
    ) -> bool:
        result = await self._session.execute(
            update(Sandbox)
            .where(
                Sandbox.id == sandbox_id,
                Sandbox.status.in_([SandboxStatus.starting.value, SandboxStatus.running.value]),
            )
            .values(
                status=SandboxStatus.completed.value,
                completed_at=completed_at,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
            )
        )
        return result.rowcount == 1

    async def fail_sandbox(
        self,
        sandbox_id: int,
        completed_at: datetime,
        error: str,
        exit_code: int | None = None,
    ) -> bool:
        """Fail a sandbox that has not reached a terminal status yet."""
        result = await self._session.execute(
            update(Sandbox)
            .where(Sandbox.id == sandbox_id, Sandbox.status.in_(_NOT_TERMINAL))
            .values(
                status=SandboxStatus.failed.value,
                completed_at=completed_at,
                exit_code=exit_code,
                stderr=error,
            )
        )
        return result.rowcount == 1

    async def timeout_sandbox(
        self,
        sandbox_id: int,
        completed_at: datetime,
        error: str = "Execution timed out",
    ) -> bool:
        """Mark an in-flight sandbox as timed out.

        Only succeeds from 'starting'/'running', so a row that already
        reached a terminal state (e.g. terminated by the user while the
        container was being killed) is never overwritten."""
        result = await self._session.execute(
            update(Sandbox)
            .where(
                Sandbox.id == sandbox_id,
                Sandbox.status.in_([SandboxStatus.starting.value, SandboxStatus.running.value]),
            )
            .values(
                status=SandboxStatus.timed_out.value,
                completed_at=completed_at,
                stderr=error,
            )
        )
        return result.rowcount == 1

    async def terminate_sandbox(
        self, sandbox_id: int, completed_at: datetime, message: str = "Execution terminated by user"
    ) -> bool:
        """Mark a queued or in-flight sandbox as terminated by the user.

        This only records the decision. The worker that owns the container
        observes the status and kills it (see
        ``app.workers.tasks._wait_for_user_termination``)."""
        result = await self._session.execute(
            update(Sandbox)
            .where(Sandbox.id == sandbox_id, Sandbox.status.in_(_NOT_TERMINAL))
            .values(
                status=SandboxStatus.terminated.value,
                completed_at=completed_at,
                stderr=message,
            )
        )
        return result.rowcount == 1

    async def fail_abandoned(
        self, grace_seconds: float, limit: int, error: str
    ) -> list[int]:
        """Fail in-flight sandboxes whose worker is gone; returns their ids.

        Abandoned means 'starting'/'running' with no row update for
        ``timeout_seconds + grace_seconds`` on the database clock: a live
        worker always reaches a terminal status well inside that window.
        FOR UPDATE SKIP LOCKED plus the status guard make concurrent
        passes partition the work, and a worker or user termination that
        commits first wins -- its row no longer matches.
        """
        in_flight = Sandbox.status.in_(
            [SandboxStatus.starting.value, SandboxStatus.running.value]
        )
        deadline = (
            Sandbox.updated_at
            + (Sandbox.timeout_seconds + grace_seconds) * timedelta(seconds=1)
        )
        stale = (
            select(Sandbox.id)
            .where(in_flight, deadline < func.now())
            .order_by(Sandbox.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        result = await self._session.execute(
            update(Sandbox)
            .where(Sandbox.id.in_(stale), in_flight)
            .values(
                status=SandboxStatus.failed.value,
                completed_at=func.now(),
                stderr=error,
            )
            .returning(Sandbox.id)
            .execution_options(synchronize_session=False)
        )
        return sorted(result.scalars().all())

    async def get_timeouts(self, sandbox_ids: set[int]) -> dict[int, int]:
        """``timeout_seconds`` for the given ids; missing rows are omitted."""
        if not sandbox_ids:
            return {}
        result = await self._session.execute(
            select(Sandbox.id, Sandbox.timeout_seconds).where(
                Sandbox.id.in_(sandbox_ids)
            )
        )
        return {row.id: row.timeout_seconds for row in result}


class SandboxEventRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def add(
        self,
        sandbox_id: int,
        sequence: int,
        event_type: str,
        payload: dict,
    ) -> SandboxEvent:
        event = SandboxEvent(
            sandbox_id=sandbox_id,
            sequence=sequence,
            event_type=event_type,
            payload=payload,
        )
        self._session.add(event)
        await self._session.flush()
        return event

    async def add_idempotent(
        self,
        sandbox_id: int,
        sequence: int,
        event_type: str,
        payload: dict,
    ) -> bool:
        stmt = (
            pg_insert(SandboxEvent)
            .values(
                sandbox_id=sandbox_id,
                sequence=sequence,
                event_type=event_type,
                payload=payload,
            )
            .on_conflict_do_nothing(
                index_elements=["sandbox_id", "sequence"]
            )
        )
        result = await self._session.execute(stmt)
        return result.rowcount == 1

    async def get_max_sequence(self, sandbox_id: int) -> int:
        from sqlalchemy import func

        result = await self._session.execute(
            select(func.coalesce(func.max(SandboxEvent.sequence), 0)).where(
                SandboxEvent.sandbox_id == sandbox_id
            )
        )
        return result.scalar_one()

    async def get_events_after_sequence(
        self, sandbox_id: int, sequence: int, limit: int = 100
    ) -> list[SandboxEvent]:
        result = await self._session.execute(
            select(SandboxEvent)
            .where(
                SandboxEvent.sandbox_id == sandbox_id,
                SandboxEvent.sequence > sequence,
            )
            .order_by(SandboxEvent.sequence.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def get_all_events(self, sandbox_id: int) -> list[SandboxEvent]:
        result = await self._session.execute(
            select(SandboxEvent)
            .where(SandboxEvent.sandbox_id == sandbox_id)
            .order_by(SandboxEvent.sequence.asc())
        )
        return list(result.scalars().all())

    async def count_events(self, sandbox_id: int) -> int:
        from sqlalchemy import func

        result = await self._session.execute(
            select(func.count(SandboxEvent.event_id)).where(
                SandboxEvent.sandbox_id == sandbox_id
            )
        )
        return result.scalar_one()
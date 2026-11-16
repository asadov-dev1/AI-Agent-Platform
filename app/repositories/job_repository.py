from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.jobs.models import BackgroundJob, JobStatus
from app.domain.conversations.models import Outbox
from app.repositories.outbox_repository import OutboxRepository


class JobRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def enqueue(self, job_type: str, payload: dict, user_id: int | None) -> BackgroundJob:
        """Creates a queued job AND its outbox row in the caller's
        transaction: the job exists if and only if its dispatch record
        does, so a broker outage can never lose accepted work."""
        job = BackgroundJob(
            job_type=job_type, status=JobStatus.queued.value, payload=payload, user_id=user_id
        )
        self._session.add(job)
        await self._session.flush()
        await OutboxRepository(self._session).add(
            task_type="job", payload={"job_id": job.id}, job_id=job.id
        )
        return job

    async def get(self, job_id: int) -> BackgroundJob | None:
        result = await self._session.execute(
            select(BackgroundJob)
            .where(BackgroundJob.id == job_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def claim(self, job_id: int) -> bool:
        """queued -> running, atomically. False if another worker already
        claimed it or it is no longer queued (duplicate delivery)."""
        result = await self._session.execute(
            update(BackgroundJob)
            .where(BackgroundJob.id == job_id, BackgroundJob.status == JobStatus.queued.value)
            .values(
                status=JobStatus.running.value,
                started_at=func.now(),
                heartbeat_at=func.now(),
                attempts=BackgroundJob.attempts + 1,
            )
        )
        return result.rowcount == 1

    async def heartbeat(self, job_id: int, attempt: int | None = None) -> bool:
        """Refreshes the lease. False means the job is no longer running
        (cancelled, or failed by the stale-job reaper) -- or, when
        ``attempt`` is given, that a newer attempt owns it (the reaper
        re-queued a presumed-dead attempt and another worker claimed it),
        which fences a slow-but-alive worker out."""
        conditions = [BackgroundJob.id == job_id, BackgroundJob.status == JobStatus.running.value]
        if attempt is not None:
            conditions.append(BackgroundJob.attempts == attempt)
        result = await self._session.execute(
            update(BackgroundJob).where(*conditions).values(heartbeat_at=func.now())
        )
        return result.rowcount == 1

    async def finish(
        self, job_id: int, status: str, error: str | None = None, attempt: int | None = None
    ) -> bool:
        """running -> terminal. Status-guarded, so a job the reaper or a
        cancellation already finished is never overwritten; ``attempt``
        additionally stops a superseded attempt finishing its successor."""
        conditions = [BackgroundJob.id == job_id, BackgroundJob.status == JobStatus.running.value]
        if attempt is not None:
            conditions.append(BackgroundJob.attempts == attempt)
        result = await self._session.execute(
            update(BackgroundJob)
            .where(*conditions)
            .values(status=status, error=error, completed_at=func.now())
        )
        return result.rowcount == 1

    async def requeue(self, job_id: int) -> bool:
        """running -> queued with a fresh dispatch record, in the caller's
        transaction (same outbox guarantee as ``enqueue``). ``attempts`` is
        kept, so the retry budget survives. False if the job is no longer
        running (finished or cancelled in the meantime)."""
        result = await self._session.execute(
            update(BackgroundJob)
            .where(BackgroundJob.id == job_id, BackgroundJob.status == JobStatus.running.value)
            .values(status=JobStatus.queued.value, heartbeat_at=None)
        )
        if result.rowcount != 1:
            return False
        # The unique (job_id, status) index allows one row per status:
        # drop the spent delivery records, keep an in-flight one.
        await self._session.execute(
            delete(Outbox).where(Outbox.job_id == job_id, Outbox.status.in_(("delivered", "failed")))
        )
        in_flight = await self._session.execute(
            select(Outbox.outbox_id).where(Outbox.job_id == job_id).limit(1)
        )
        if in_flight.first() is None:
            await OutboxRepository(self._session).add(
                task_type="job", payload={"job_id": job_id}, job_id=job_id
            )
        return True

    async def cancel(self, job_id: int) -> bool:
        result = await self._session.execute(
            update(BackgroundJob)
            .where(
                BackgroundJob.id == job_id,
                BackgroundJob.status.in_((JobStatus.queued.value, JobStatus.running.value)),
            )
            .values(status=JobStatus.cancelled.value, completed_at=func.now())
        )
        return result.rowcount == 1

    async def fail_queued(self, job_id: int, error: str) -> bool:
        result = await self._session.execute(
            update(BackgroundJob)
            .where(BackgroundJob.id == job_id, BackgroundJob.status == JobStatus.queued.value)
            .values(status=JobStatus.failed.value, error=error, completed_at=func.now())
        )
        return result.rowcount == 1

    async def lock_stale_running(
        self, stale_after_seconds: float, limit: int
    ) -> list[BackgroundJob]:
        """Running jobs whose worker stopped heart-beating. Rows are
        locked SKIP LOCKED so concurrent reapers never fight over one."""
        result = await self._session.execute(
            select(BackgroundJob)
            .where(
                BackgroundJob.status == JobStatus.running.value,
                func.coalesce(BackgroundJob.heartbeat_at, BackgroundJob.started_at)
                < func.now() - text(f"interval '{float(stale_after_seconds)} seconds'"),
            )
            .order_by(BackgroundJob.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return list(result.scalars().all())

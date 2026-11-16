"""Background job execution (file processing, workflow runs, evaluation
runs).

A job type registers a JobHandler. ``run_job`` is the one place that
owns the job lifecycle:

    queued --claim--> running --> completed | failed | cancelled

* The claim is an atomic status transition, so a duplicate delivery
  (the outbox is at-least-once) is a no-op.
* The attempt runs under a wall-clock deadline (the worker uses Celery's
  threads pool, where Celery's own time limits are not enforced).
* A heartbeat keeps the lease fresh. If it finds the job no longer
  ``running`` (cancelled by the user, or failed by the stale-job
  reaper), the attempt is cancelled at its current await.
* Jobs are NOT retried automatically: a workflow or evaluation run
  spends provider budget, so re-running one is the user's decision.
  ``on_failure`` moves the domain row (file, run, ...) to its own failed
  state so nothing user-visible stays "running" forever.
"""
import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.domain.jobs.models import BackgroundJob, JobStatus
from app.repositories.job_repository import JobRepository

logger = get_logger(__name__)


@dataclass(frozen=True)
class JobHandler:
    # Does the work. Owns its own commits; must leave the domain row in a
    # terminal state on success.
    run: Callable[[AsyncSession, BackgroundJob], Awaitable[None]]
    # Moves the domain row to failed/cancelled. Called in a fresh session
    # after the attempt's own session was rolled back.
    on_failure: Callable[[AsyncSession, BackgroundJob, str, str], Awaitable[None]]
    timeout_seconds: Callable[[], float]


JOB_HANDLERS: dict[str, JobHandler] = {}


def register_job_handler(job_type: str, handler: JobHandler) -> None:
    JOB_HANDLERS[job_type] = handler


class JobCancelled(Exception):
    """The job stopped being 'running' while it was executing."""


async def _finish_failed(job_id: int, status: str, error: str) -> None:
    """Terminal failure/cancellation, recorded in a fresh session."""
    async with new_worker_session_context() as session:
        repo = JobRepository(session)
        job = await repo.get(job_id)
        if job is None:
            return
        handler = JOB_HANDLERS.get(job.job_type)
        if handler is not None:
            try:
                await handler.on_failure(session, job, status, error)
            except Exception:
                await session.rollback()
                logger.error("job_on_failure_hook_failed", exc_info=True, extra={"job_id": job_id})
        if status == JobStatus.failed.value:
            await repo.finish(job_id, status, error)
        await session.commit()


async def run_job(job_id: int) -> str:
    """Runs one job to a terminal state. Returns the final status (or
    'skipped' when there was nothing to do)."""
    settings = get_settings()
    async with new_worker_session_context() as session:
        repo = JobRepository(session)
        job = await repo.get(job_id)
        if job is None:
            logger.warning("job_missing", extra={"job_id": job_id})
            return "skipped"
        # Plain values, read once: a rollback below expires the ORM object,
        # and touching an expired attribute would trigger implicit I/O.
        job_type, seen_status = job.job_type, job.status
        handler = JOB_HANDLERS.get(job_type)
        if handler is None:
            await repo.fail_queued(job_id, f"unsupported job type: {job_type}")
            await session.commit()
            logger.error("job_type_unsupported", extra={"job_id": job_id, "job_type": job_type})
            return JobStatus.failed.value
        if not await repo.claim(job_id):
            await session.rollback()
            logger.info("job_claim_skipped", extra={"job_id": job_id, "status": seen_status})
            return "skipped"
        await session.commit()

        owner = asyncio.current_task()
        state = {"cancelled": False}

        async def _beat() -> None:
            while True:
                await asyncio.sleep(settings.job_heartbeat_interval_seconds)
                try:
                    async with new_worker_session_context() as hb_session:
                        alive = await JobRepository(hb_session).heartbeat(job_id)
                        await hb_session.commit()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning("job_heartbeat_failed", exc_info=True, extra={"job_id": job_id})
                    continue
                if not alive:
                    state["cancelled"] = True
                    if owner is not None:
                        owner.cancel()
                    return

        beat = asyncio.create_task(_beat())
        deadline = handler.timeout_seconds()
        timeout_scope = asyncio.timeout(deadline)
        try:
            try:
                async with timeout_scope:
                    await handler.run(session, job)
            except asyncio.CancelledError:
                if state["cancelled"]:
                    if owner is not None:
                        owner.uncancel()
                    raise JobCancelled() from None
                raise
            finished = await repo.finish(job_id, JobStatus.completed.value)
            await session.commit()
            if not finished:
                # Cancelled/reaped between the handler's last commit and here.
                return "skipped"
            logger.info("job_completed", extra={"job_id": job_id, "job_type": job_type})
            return JobStatus.completed.value
        except JobCancelled:
            await session.rollback()
            logger.info("job_cancelled", extra={"job_id": job_id, "job_type": job_type})
            await _finish_failed(job_id, JobStatus.cancelled.value, "Cancelled")
            return JobStatus.cancelled.value
        except TimeoutError:
            await session.rollback()
            if not timeout_scope.expired():
                error = "Internal error"
                logger.error("job_failed", exc_info=True, extra={"job_id": job_id})
            else:
                error = f"Exceeded the time limit ({deadline:g}s)"
                logger.warning("job_deadline_exceeded", extra={"job_id": job_id})
            await _finish_failed(job_id, JobStatus.failed.value, error)
            return JobStatus.failed.value
        except Exception as exc:
            await session.rollback()
            logger.error(
                "job_failed", exc_info=True, extra={"job_id": job_id, "job_type": job_type}
            )
            # Only messages of the application's own error types are safe
            # to show to the user; anything else is an internal detail.
            from app.core.exceptions import AppError

            error = exc.message if isinstance(exc, AppError) else "Internal error"
            await _finish_failed(job_id, JobStatus.failed.value, error)
            return JobStatus.failed.value
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat


async def recover_stale_jobs(limit: int = 50) -> int:
    """Fails running jobs whose worker died (no heartbeat for
    job_stale_after_seconds). Returns how many were failed."""
    settings = get_settings()
    async with new_worker_session_context() as session:
        stale = await JobRepository(session).lock_stale_running(
            settings.job_stale_after_seconds, limit
        )
        stale_ids = [job.id for job in stale]
        await session.rollback()  # release the locks; _finish_failed is status-guarded
    for job_id in stale_ids:
        logger.warning("job_stale_failed", extra={"job_id": job_id})
        await _finish_failed(job_id, JobStatus.failed.value, "The worker running this job stopped responding")
    return len(stale_ids)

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
* A job that fails by itself (error, deadline) is NOT retried
  automatically: a workflow or evaluation run spends provider budget, so
  re-running one is the user's decision. ``on_failure`` moves the domain
  row (file, run, ...) to its own failed state so nothing user-visible
  stays "running" forever.
* Worker death is different: it is infrastructure failure, not a verdict
  on the work. A handler registered ``resumable`` (its ``run`` continues
  from durable progress, as workflow runs do) is re-queued by the stale-job
  reaper, up to JOB_MAX_ATTEMPTS attempts; other jobs are failed. The
  attempt number fences a slow-but-alive old worker out of its successor's
  heartbeat and completion -- and out of ``on_failure``: an attempt that
  lost its lease to a newer claim stops without touching the domain row.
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
    # True only if ``run`` can safely be invoked again after a worker died
    # mid-attempt (it must resume from durable progress, not start over).
    resumable: bool = False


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
        attempt = (await repo.get(job_id)).attempts

        owner = asyncio.current_task()
        state = {"cancelled": False}

        async def _beat() -> None:
            while True:
                await asyncio.sleep(settings.job_heartbeat_interval_seconds)
                try:
                    async with new_worker_session_context() as hb_session:
                        alive = await JobRepository(hb_session).heartbeat(job_id, attempt)
                        await hb_session.commit()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.warning("job_heartbeat_failed", exc_info=True, extra={"job_id": job_id})
                    continue
                if not alive:
                    # Not alive is either "stopped" (cancelled / failed by the
                    # reaper) or "lease lost": the reaper re-queued this
                    # presumed-dead attempt and a newer claim owns the job.
                    # A lost lease must not run on_failure: the job row (and
                    # its payload) now belong to the newer attempt, and
                    # failing/cancelling the domain row would hit that
                    # attempt's work, not this one's.
                    try:
                        async with new_worker_session_context() as hb_session:
                            current = await JobRepository(hb_session).get(job_id)
                            state["lease_lost"] = (
                                current is not None
                                and current.status in (JobStatus.queued.value, JobStatus.running.value)
                                and current.attempts != attempt
                            )
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.warning("job_lease_probe_failed", exc_info=True, extra={"job_id": job_id})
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
            finished = await repo.finish(job_id, JobStatus.completed.value, attempt=attempt)
            await session.commit()
            if not finished:
                # Cancelled/reaped between the handler's last commit and here.
                return "skipped"
            logger.info("job_completed", extra={"job_id": job_id, "job_type": job_type})
            return JobStatus.completed.value
        except JobCancelled:
            await session.rollback()
            if state.get("lease_lost"):
                logger.warning("job_lease_lost", extra={"job_id": job_id, "job_type": job_type, "attempt": attempt})
                return "skipped"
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
    """Handles running jobs whose worker died (no heartbeat for
    job_stale_after_seconds): resumable ones with attempts left are
    re-queued, everything else is failed. Returns how many were handled."""
    settings = get_settings()
    to_fail: list[int] = []
    requeued = 0
    async with new_worker_session_context() as session:
        repo = JobRepository(session)
        stale = await repo.lock_stale_running(settings.job_stale_after_seconds, limit)
        for job in stale:
            handler = JOB_HANDLERS.get(job.job_type)
            if (
                handler is not None
                and handler.resumable
                and job.attempts < settings.job_max_attempts
                and await repo.requeue(job.id)
            ):
                requeued += 1
                logger.warning(
                    "job_requeued_after_worker_loss",
                    extra={"job_id": job.id, "job_type": job.job_type, "attempts": job.attempts},
                )
            else:
                to_fail.append(job.id)
        # Commits the re-queues and releases every lock; _finish_failed below
        # is status-guarded.
        await session.commit()
    for job_id in to_fail:
        logger.warning("job_stale_failed", extra={"job_id": job_id})
        await _finish_failed(
            job_id, JobStatus.failed.value, "The worker running this job stopped responding"
        )
    return requeued + len(to_fail)

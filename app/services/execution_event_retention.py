"""Execution-event retention: compaction and archiving.

``execution_events`` is the durable log behind live progress (SSE), stream
resume, history and orchestration resume. It only grows. This module
bounds the hot table without weakening any of those guarantees.

Policy (settings ``EXECUTION_EVENT_*``):

1. **Compaction** -- for terminal executions finished more than
   ``execution_event_delta_retention_hours`` ago, delete the
   ``reply_delta`` rows. Measured: they are the highest-volume event type
   (one row per streaming flush, ~10/s while a reply streams, against ~6
   lifecycle rows per execution). They are superseded once the execution
   is terminal: the reply is on the message row and in ``message_update``,
   and clients replace streamed text with it (frontend reply-stream.ts).
2. **Archiving** -- for terminal executions finished more than
   ``execution_event_archive_after_days`` ago, move ALL remaining events
   into ``execution_events_archive`` (event_id, sequence, created_at kept).
   Every reader goes through ExecutionEventRepository, which reads the
   union of both tables, so history, replay and resume are unchanged.

Safety:

* Only status completed/failed/cancelled is eligible. No code path moves a
  terminal execution back to pending/running (recovery acts on open
  executions only), so nothing that may still run or be recovered is
  touched. The age window additionally keeps recent finished executions
  intact for reconnects and debugging.
* Each batch is ONE transaction: the execution rows are locked
  ``FOR UPDATE SKIP LOCKED`` (re-checking eligibility under the lock),
  their events are deleted / moved, and the marker column is set. The
  lock conflicts with the row lock every event append takes and with the
  FK check of any event insert, so a concurrent writer is never lost or
  half-moved: it either commits first (and its row is processed) or waits
  for this short transaction. SKIP LOCKED means a busy execution is
  simply left for the next pass, and two concurrent runs take disjoint
  batches.
* Interrupted runs lose nothing: an uncommitted batch rolls back as a
  whole; markers make every committed batch skip on the next pass, so the
  task is idempotent and resumes where it stopped.
"""
from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, insert, literal_column, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.metrics import (
    EVENT_RETENTION_BACKLOG,
    EVENT_RETENTION_DURATION,
    EVENT_RETENTION_FAILURES,
    EVENT_RETENTION_ROWS,
)
from app.domain.conversations.models import (
    Execution,
    ExecutionEvent,
    ExecutionEventArchive,
)

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = ("completed", "failed", "cancelled")
SUPERSEDED_EVENT_TYPES = ("reply_delta",)


@dataclass
class RetentionReport:
    executions_compacted: int = 0
    rows_compacted: int = 0
    executions_archived: int = 0
    rows_archived: int = 0
    batches: int = 0
    failures: int = 0
    compaction_backlog: int = 0
    archive_backlog: int = 0
    duration_seconds: float = 0.0

    def as_dict(self) -> dict:
        return asdict(self)


def _due(marker, cutoff: datetime):
    return (
        Execution.status.in_(TERMINAL_STATUSES),
        marker.is_(None),
        Execution.completed_at < cutoff,
    )


async def _lock_batch(session: AsyncSession, marker, cutoff: datetime, limit: int) -> list[int]:
    """Oldest eligible executions, locked; eligibility re-checked under
    the lock (FOR UPDATE re-evaluates the WHERE on the latest row)."""
    rows = await session.execute(
        select(Execution.id)
        .where(*_due(marker, cutoff))
        .order_by(Execution.completed_at.asc(), Execution.id.asc())
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    return [r[0] for r in rows.all()]


async def compact_batch(session: AsyncSession, cutoff: datetime, limit: int) -> tuple[int, int]:
    """Deletes superseded rows of one batch; returns (executions, rows).
    The caller commits."""
    ids = await _lock_batch(session, Execution.events_compacted_at, cutoff, limit)
    if not ids:
        return 0, 0
    deleted = await session.execute(
        delete(ExecutionEvent).where(
            ExecutionEvent.execution_id.in_(ids),
            ExecutionEvent.event_type.in_(SUPERSEDED_EVENT_TYPES),
        )
    )
    await session.execute(
        update(Execution).where(Execution.id.in_(ids)).values(events_compacted_at=func.now())
    )
    return len(ids), deleted.rowcount or 0


async def archive_batch(session: AsyncSession, cutoff: datetime, limit: int) -> tuple[int, int, int]:
    """Moves one batch of executions' events to the archive; returns
    (executions, rows archived, superseded rows dropped). Superseded rows
    still present (compaction disabled or behind) are dropped, not
    archived. The caller commits."""
    ids = await _lock_batch(session, Execution.events_archived_at, cutoff, limit)
    if not ids:
        return 0, 0, 0
    dropped = await session.execute(
        delete(ExecutionEvent).where(
            ExecutionEvent.execution_id.in_(ids),
            ExecutionEvent.event_type.in_(SUPERSEDED_EVENT_TYPES),
        )
    )
    columns = ("event_id", "execution_id", "sequence", "event_type", "payload", "created_at")
    moved = (
        delete(ExecutionEvent)
        .where(ExecutionEvent.execution_id.in_(ids))
        .returning(*(getattr(ExecutionEvent, c) for c in columns))
        .cte("moved")
    )
    # DELETE ... RETURNING feeding INSERT in one statement: a row is in
    # exactly one table at every instant any other transaction can see.
    # ON CONFLICT is impossible here (the archive only ever receives a
    # row once, under the lock above); if it ever happened the statement
    # fails and the whole batch rolls back -- nothing is lost.
    result = await session.execute(
        insert(ExecutionEventArchive)
        .from_select(list(columns), select(*(moved.c[c] for c in columns)))
        .returning(literal_column("1"))
    )
    archived = len(result.all())
    now = func.now()
    await session.execute(
        update(Execution)
        .where(Execution.id.in_(ids))
        .values(events_archived_at=now, events_compacted_at=func.coalesce(Execution.events_compacted_at, now))
    )
    return len(ids), archived, dropped.rowcount or 0


async def backlog(session: AsyncSession, settings: Settings, now: datetime) -> tuple[int, int]:
    """Executions currently due for compaction / archiving (served by the
    two partial indexes)."""
    delta_cutoff, archive_cutoff = cutoffs(settings, now)
    compaction = await session.scalar(
        select(func.count()).select_from(Execution).where(*_due(Execution.events_compacted_at, delta_cutoff))
    )
    archive = await session.scalar(
        select(func.count()).select_from(Execution).where(*_due(Execution.events_archived_at, archive_cutoff))
    )
    return int(compaction or 0), int(archive or 0)


def cutoffs(settings: Settings, now: datetime) -> tuple[datetime, datetime]:
    return (
        now - timedelta(hours=settings.execution_event_delta_retention_hours),
        now - timedelta(days=settings.execution_event_archive_after_days),
    )


async def run_retention_pass(
    session_factory: async_sessionmaker,
    settings: Settings,
    *,
    now: datetime | None = None,
    max_batches: int | None = None,
) -> RetentionReport:
    """One bounded pass: archive first (oldest data, biggest win), then
    compact, at most ``max_batches`` transactions in total. A failing
    batch is rolled back, counted and ends the pass; the next pass
    retries it."""
    report = RetentionReport()
    started = time.monotonic()
    if not settings.execution_event_retention_enabled:
        return report
    now = now or datetime.now(timezone.utc)
    delta_cutoff, archive_cutoff = cutoffs(settings, now)
    budget = max_batches or settings.execution_event_retention_max_batches
    size = settings.execution_event_retention_batch_size

    for phase in ("archive", "compact"):
        while report.batches < budget:
            try:
                async with session_factory() as session:
                    if phase == "archive":
                        n, rows, dropped = await archive_batch(session, archive_cutoff, size)
                    else:
                        n, rows = await compact_batch(session, delta_cutoff, size)
                        dropped = 0
                    await session.commit()
            except Exception:
                report.failures += 1
                EVENT_RETENTION_FAILURES.labels(phase).inc()
                logger.exception("execution_event_retention_batch_failed", extra={"phase": phase})
                break
            if n == 0:
                break
            report.batches += 1
            if phase == "archive":
                report.executions_archived += n
                report.rows_archived += rows
                report.rows_compacted += dropped
                EVENT_RETENTION_ROWS.labels("archived").inc(rows)
                EVENT_RETENTION_ROWS.labels("compacted").inc(dropped)
            else:
                report.executions_compacted += n
                report.rows_compacted += rows
                EVENT_RETENTION_ROWS.labels("compacted").inc(rows)
            if n < size:
                break
        if report.failures:
            break

    try:
        async with session_factory() as session:
            report.compaction_backlog, report.archive_backlog = await backlog(session, settings, now)
        EVENT_RETENTION_BACKLOG.labels("compact").set(report.compaction_backlog)
        EVENT_RETENTION_BACKLOG.labels("archive").set(report.archive_backlog)
    except Exception:
        report.failures += 1
        EVENT_RETENTION_FAILURES.labels("backlog").inc()
        logger.exception("execution_event_retention_backlog_failed")

    report.duration_seconds = round(time.monotonic() - started, 3)
    EVENT_RETENTION_DURATION.observe(report.duration_seconds)
    logger.info("execution_event_retention_pass", extra=report.as_dict())
    return report

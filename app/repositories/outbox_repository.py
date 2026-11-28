from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.conversations.models import Outbox


def _with_trace(payload: dict) -> dict:
    """Carries the enqueuing request's W3C trace context through the durable
    outbox, so the worker's logs join the originating API request's trace
    even though Beat (not the API) publishes the task."""
    from app.core.tracing import current_traceparent

    traceparent = current_traceparent()
    if traceparent and "traceparent" not in payload:
        return {**payload, "traceparent": traceparent}
    return payload


class OutboxRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    def _hint_dispatch(self, task_type: str) -> None:
        """Dispatch the new row right after commit instead of at the next
        Beat tick (app/workers/queue.py, schedule_dispatch_after_commit).
        Chat rows are skipped: ChatService sends the same hint itself
        after its commit (one hint per send, see ee58115). The row stays
        the durable hand-off; Beat still dispatches it if the hint fails."""
        if task_type == "chat":
            return
        from app.workers.queue import schedule_dispatch_after_commit

        schedule_dispatch_after_commit(self._session)

    async def add(
        self,
        task_type: str,
        payload: dict,
        message_id: int | None = None,
        sandbox_id: int | None = None,
        job_id: int | None = None,
    ) -> Outbox:
        if sum(ref is not None for ref in (message_id, sandbox_id, job_id)) != 1:
            raise ValueError(
                "Exactly one of message_id, sandbox_id or job_id must be provided"
            )
        outbox = Outbox(
            message_id=message_id,
            sandbox_id=sandbox_id,
            job_id=job_id,
            task_type=task_type,
            status="pending",
            payload=_with_trace(payload),
        )
        self._session.add(outbox)
        await self._session.flush()
        self._hint_dispatch(task_type)
        return outbox

    async def add_idempotent(
        self,
        task_type: str,
        payload: dict,
        message_id: int | None = None,
        sandbox_id: int | None = None,
    ) -> bool:
        """Atomically add an outbox entry if one doesn't already exist for this message/task."""
        if (message_id is None) == (sandbox_id is None):
            raise ValueError("Exactly one of message_id or sandbox_id must be provided")
        
        if message_id is not None:
            index_elements = ["message_id", "status"]
            index_where = text("message_id IS NOT NULL")
            values = {"message_id": message_id}
        else:
            index_elements = ["sandbox_id", "status"]
            index_where = text("sandbox_id IS NOT NULL")
            values = {"sandbox_id": sandbox_id}

        stmt = (
            pg_insert(Outbox)
            .values(
                **values,
                task_type=task_type,
                status="pending",
                payload=_with_trace(payload),
            )
            # Both unique indexes are partial, so PostgreSQL requires the
            # matching predicate to infer the conflict target.
            .on_conflict_do_nothing(
                index_elements=index_elements,
                index_where=index_where,
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 1:
            self._hint_dispatch(task_type)
            return True
        return False

    async def get_pending(self, limit: int = 100) -> list[Outbox]:
        result = await self._session.execute(
            select(Outbox)
            .where(Outbox.status == "pending")
            .order_by(Outbox.created_at.asc(), Outbox.outbox_id.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def get_by_message_id(self, message_id: int) -> Optional[Outbox]:
        # A message can legitimately have both a delivered row and a newer
        # pending row (for example, an explicit re-queue), so "the" outbox
        # row is the newest one rather than an arbitrary single row.
        result = await self._session.execute(
            select(Outbox)
            .where(Outbox.message_id == message_id)
            .order_by(Outbox.outbox_id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_by_sandbox_id(self, sandbox_id: int) -> Optional[Outbox]:
        result = await self._session.execute(
            select(Outbox)
            .where(Outbox.sandbox_id == sandbox_id)
            .order_by(Outbox.outbox_id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def claim_pending(self, outbox_id: int) -> Optional[Outbox]:
        """Atomically claim a pending outbox entry for delivery.

        Returns the claimed outbox, or None if another dispatcher owns it
        or it is no longer pending. The row lock is held until the caller
        commits, so concurrent pollers cannot publish the same row.
        """
        result = await self._session.execute(
            select(Outbox)
            .where(Outbox.outbox_id == outbox_id, Outbox.status == "pending")
            .with_for_update(skip_locked=True)
        )
        outbox = result.scalar_one_or_none()
        if outbox:
            outbox.status = "delivering"
            outbox.attempts = (outbox.attempts or 0) + 1
            await self._session.flush()
        return outbox

    async def mark_delivered(self, outbox_id: int) -> bool:
        result = await self._session.execute(
            update(Outbox)
            .where(Outbox.outbox_id == outbox_id, Outbox.status == "delivering")
            .values(
                status="delivered",
                delivered_at=datetime.now(timezone.utc),
                last_error=None,
            )
        )
        return result.rowcount == 1

    async def mark_failed(
        self,
        outbox_id: int,
        error: str | None = None,
        *,
        terminal: bool = False,
    ) -> bool:
        """Record a failed delivery attempt.

        ``terminal=False`` returns the row to ``pending`` so the next poll
        retries it (transient broker failure). ``terminal=True`` writes
        ``failed`` and is used for work that can never be dispatched, such
        as an unknown task type or a malformed payload.
        """
        result = await self._session.execute(
            update(Outbox)
            .where(Outbox.outbox_id == outbox_id, Outbox.status == "delivering")
            .values(
                status="failed" if terminal else "pending",
                last_error=error,
            )
        )
        return result.rowcount == 1

    async def requeue_for_message(self, message_id: int) -> str:
        """Makes the outbox poller publish this message's chat task again
        (stale-execution recovery), in the caller's transaction.

        Returns ``"requeued"`` when the delivered row was returned to
        ``pending``; ``"already_queued"`` when a row is already waiting
        for the poller (nothing to do -- and resetting the delivered row
        would violate the one-row-per-status unique index); ``"missing"``
        when there is no dispatchable row at all.
        """
        result = await self._session.execute(
            select(Outbox)
            .where(Outbox.message_id == message_id)
            .order_by(Outbox.outbox_id.desc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        rows = list(result.scalars().all())
        if any(row.status in ("pending", "delivering") for row in rows):
            return "already_queued"
        delivered = next((row for row in rows if row.status == "delivered"), None)
        if delivered is None:
            return "missing"
        delivered.status = "pending"
        delivered.delivered_at = None
        await self._session.flush()
        return "requeued"

    async def cleanup_delivered(self, older_than: datetime) -> int:
        result = await self._session.execute(
            select(Outbox).where(
                Outbox.status == "delivered",
                Outbox.delivered_at < older_than,
            )
        )
        entries = list(result.scalars().all())
        for entry in entries:
            await self._session.delete(entry)
        return len(entries)
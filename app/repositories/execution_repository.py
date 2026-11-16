from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Optional

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.conversations.models import Execution


_OPEN_STATUSES = ("pending", "running")

HEARTBEAT_ALIVE = "alive"
HEARTBEAT_FINISHED = "finished"
HEARTBEAT_LOST = "lost"


@dataclass(frozen=True)
class StaleExecution:
    """One stale execution, row-locked by the caller's transaction."""

    execution: Execution
    # Seconds since the execution was created (database clock).
    age_seconds: float
    # How long a worker was observed alive on the current claim, i.e.
    # last heartbeat minus claim time. 0 when it was never claimed.
    observed_runtime_ms: int


def _older_than(column, seconds: float):
    return column < func.now() - timedelta(seconds=seconds)


class ExecutionRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def create(
        self,
        execution_id: int,
        conversation_id: int,
        user_id: int,
        status: str,
        selected_agent_id: str | None = None,
        selected_model: str | None = None,
    ) -> Execution:
        execution = Execution(
            id=execution_id,
            conversation_id=conversation_id,
            user_id=user_id,
            status=status,
            selected_agent_id=selected_agent_id,
            selected_model=selected_model,
        )
        self._session.add(execution)
        await self._session.flush()
        return execution

    async def get_by_id(self, execution_id: int) -> Optional[Execution]:
        return await self._session.get(Execution, execution_id)

    async def get_fresh(self, execution_id: int) -> Optional[Execution]:
        result = await self._session.execute(
            select(Execution)
            .where(Execution.id == execution_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def get_by_message_id(self, message_id: int) -> Optional[Execution]:
        return await self._session.get(Execution, message_id)

    async def get_owned(self, execution_id: int, user_id: int) -> Optional[Execution]:
        """Loads an execution ONLY if it belongs to user_id (IDOR guard:
        user-facing callers never fetch an execution by id alone)."""
        result = await self._session.execute(
            select(Execution).where(
                Execution.id == execution_id, Execution.user_id == user_id
            )
        )
        return result.scalar_one_or_none()

    async def list_owned_page(
        self,
        user_id: int,
        *,
        conversation_id: int | None,
        before_id: int | None,
        limit: int,
    ) -> list[Execution]:
        """One page of the user's executions, newest first (keyset on id,
        a unique monotonic key; the row count is always capped in SQL).
        Optionally narrowed to one conversation."""
        statement = select(Execution).where(Execution.user_id == user_id)
        if conversation_id is not None:
            statement = statement.where(Execution.conversation_id == conversation_id)
        if before_id is not None:
            statement = statement.where(Execution.id < before_id)
        result = await self._session.execute(
            statement.order_by(Execution.id.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def latest_id_in_conversation(self, conversation_id: int, user_id: int) -> int:
        """The newest execution id in the user's conversation, 0 if none."""
        result = await self._session.execute(
            select(func.coalesce(func.max(Execution.id), 0)).where(
                Execution.conversation_id == conversation_id,
                Execution.user_id == user_id,
            )
        )
        return result.scalar_one()

    async def list_for_stream(
        self,
        conversation_id: int,
        user_id: int,
        *,
        tracked_ids: Iterable[int],
        after_id: int | None,
        include_open: bool,
        limit: int,
    ) -> list[tuple[int, str]]:
        """(id, status) of the executions a live stream of one
        conversation must follow, newest first, capped by ``limit``.

        Always scoped to conversation_id AND user_id, so an execution id
        supplied by a client (a resume cursor) that belongs to someone
        else, or to another conversation, simply does not come back.

        Selected: the already-tracked ids; executions newer than
        ``after_id`` (None = none); and, when ``include_open`` is set,
        every execution that is still pending/running.
        """
        tracked = list(tracked_ids)
        selectors = []
        if tracked:
            selectors.append(Execution.id.in_(tracked))
        if after_id is not None:
            selectors.append(Execution.id > after_id)
        if include_open:
            selectors.append(Execution.status.in_(_OPEN_STATUSES))
        if not selectors:
            return []
        result = await self._session.execute(
            select(Execution.id, Execution.status)
            .where(
                Execution.conversation_id == conversation_id,
                Execution.user_id == user_id,
                or_(*selectors),
            )
            .order_by(Execution.id.desc())
            .limit(limit)
        )
        return [(row.id, row.status) for row in result.all()]

    async def update_status(
        self,
        execution_id: int,
        status: str,
        started_at: datetime | None = None,
        completed_at: datetime | None = None,
    ) -> bool:
        values: dict[str, datetime | str] = {"status": status}
        if started_at is not None:
            values["started_at"] = started_at
        if completed_at is not None:
            values["completed_at"] = completed_at

        result = await self._session.execute(
            update(Execution).where(Execution.id == execution_id).values(**values)
        )
        return result.rowcount == 1

    async def claim_running(self, execution_id: int, started_at: datetime) -> bool:
        """Atomically claim an execution for processing by setting status to running.
        Only succeeds if current status is 'pending'."""
        result = await self._session.execute(
            update(Execution)
            .where(Execution.id == execution_id, Execution.status == "pending")
            .values(status="running", started_at=started_at, heartbeat_at=func.now())
        )
        return result.rowcount == 1

    async def release_claim(
        self, execution_id: int, recovery_count: int | None = None
    ) -> bool:
        """Returns a claimed ('running') execution to 'pending' so a
        scheduled retry of the same task can claim it again. Without this
        a retried attempt fails claim_running and silently no-ops, leaving
        the message pending forever.

        ``recovery_count`` is the fencing token the caller claimed under.
        When given, the release only applies to that same claim: a worker
        whose execution was re-queued by the reaper and re-claimed by
        another worker must not release the other worker's claim.

        heartbeat_at is reset so the reaper's pending-staleness clock
        starts at the release, not at the original creation time.
        """
        conditions = [Execution.id == execution_id, Execution.status == "running"]
        if recovery_count is not None:
            conditions.append(Execution.recovery_count == recovery_count)
        result = await self._session.execute(
            update(Execution)
            .where(*conditions)
            .values(status="pending", started_at=None, heartbeat_at=func.now())
        )
        return result.rowcount == 1

    async def heartbeat(self, execution_id: int, recovery_count: int) -> str:
        """Extends the lease of a running execution.

        Returns HEARTBEAT_ALIVE when the lease was extended;
        HEARTBEAT_LOST when the execution was re-queued underneath this
        claim (recovery_count moved on) or no longer exists -- the caller
        must stop working on it; HEARTBEAT_FINISHED when the execution
        simply left 'running' under the same claim (the owning worker's
        own completion/failure/release), which is not a lost lease.
        """
        result = await self._session.execute(
            update(Execution)
            .where(
                Execution.id == execution_id,
                Execution.status == "running",
                Execution.recovery_count == recovery_count,
            )
            .values(heartbeat_at=func.now())
        )
        if result.rowcount == 1:
            return HEARTBEAT_ALIVE
        current = (
            await self._session.execute(
                select(Execution.recovery_count, Execution.status).where(
                    Execution.id == execution_id
                )
            )
        ).one_or_none()
        if current is None or current[0] != recovery_count:
            return HEARTBEAT_LOST
        if current[1] == "cancelled":
            # Cancelled by its owner (POST /executions/{id}/cancel): the
            # worker must stop, exactly as if it had lost the lease.
            return HEARTBEAT_LOST
        return HEARTBEAT_FINISHED

    async def cancel_open(self, execution_id: int, user_id: int) -> bool:
        """pending/running -> cancelled, for the owner only. False if the
        execution is not theirs or is already terminal."""
        result = await self._session.execute(
            update(Execution)
            .where(
                Execution.id == execution_id,
                Execution.user_id == user_id,
                Execution.status.in_(("pending", "running")),
            )
            .values(status="cancelled", completed_at=func.now())
        )
        return result.rowcount == 1

    async def lock_next_stale(
        self,
        *,
        after_id: int,
        running_stale_seconds: float,
        pending_stale_seconds: float,
    ) -> StaleExecution | None:
        """Locks and returns the next stale open execution with id >
        ``after_id``, or None.

        Stale means: 'running' with no heartbeat for
        ``running_stale_seconds`` (its worker is gone), or 'pending' with
        no activity for ``pending_stale_seconds`` (its task was lost
        before a worker claimed it). All comparisons use the database
        clock.

        FOR UPDATE SKIP LOCKED makes concurrent reapers partition the
        work instead of blocking or double-processing, and the staleness
        predicate is evaluated under the lock, so a worker that
        heartbeats, completes or claims the row first wins the race: its
        row no longer matches. The lock is held until the caller commits.
        """
        last_seen_running = func.coalesce(
            Execution.heartbeat_at, Execution.started_at, Execution.created_at
        )
        last_seen_pending = func.coalesce(Execution.heartbeat_at, Execution.created_at)
        age_seconds = func.extract("epoch", func.now() - Execution.created_at)
        observed_runtime_ms = func.coalesce(
            func.extract("epoch", Execution.heartbeat_at - Execution.started_at) * 1000,
            0,
        )
        result = await self._session.execute(
            select(Execution, age_seconds, observed_runtime_ms)
            .where(
                Execution.id > after_id,
                or_(
                    and_(
                        Execution.status == "running",
                        _older_than(last_seen_running, running_stale_seconds),
                    ),
                    and_(
                        Execution.status == "pending",
                        _older_than(last_seen_pending, pending_stale_seconds),
                    ),
                ),
            )
            .order_by(Execution.id.asc())
            .limit(1)
            .with_for_update(skip_locked=True, of=Execution)
            .execution_options(populate_existing=True)
        )
        row = result.one_or_none()
        if row is None:
            return None
        execution, age, runtime_ms = row
        return StaleExecution(
            execution=execution,
            age_seconds=float(age),
            observed_runtime_ms=max(int(runtime_ms), 0),
        )

    async def requeue_for_recovery(self, execution_id: int) -> bool:
        """Returns an open execution to 'pending' for another attempt and
        spends one unit of its recovery budget. Bumping recovery_count
        also fences off the previous claim (see heartbeat())."""
        result = await self._session.execute(
            update(Execution)
            .where(Execution.id == execution_id, Execution.status.in_(_OPEN_STATUSES))
            .values(
                status="pending",
                started_at=None,
                heartbeat_at=func.now(),
                recovery_count=Execution.recovery_count + 1,
            )
        )
        return result.rowcount == 1

    async def complete_open(self, execution_id: int, completed_at: datetime) -> bool:
        """Closes an open execution whose message is ALREADY completed
        (reconciliation only -- the normal path is complete_execution)."""
        result = await self._session.execute(
            update(Execution)
            .where(Execution.id == execution_id, Execution.status.in_(_OPEN_STATUSES))
            .values(status="completed", completed_at=completed_at)
        )
        return result.rowcount == 1

    async def complete_execution(
        self,
        execution_id: int,
        completed_at: datetime,
    ) -> bool:
        result = await self._session.execute(
            update(Execution)
            .where(Execution.id == execution_id, Execution.status == "running")
            .values(status="completed", completed_at=completed_at)
        )
        return result.rowcount == 1

    async def fail_execution(
        self,
        execution_id: int,
        completed_at: datetime,
    ) -> bool:
        result = await self._session.execute(
            update(Execution)
            .where(Execution.id == execution_id, Execution.status.in_(("pending", "running")))
            .values(status="failed", completed_at=completed_at)
        )
        return result.rowcount == 1

    async def get_pending_older_than(self, threshold: datetime) -> list[Execution]:
        result = await self._session.execute(
            select(Execution)
            .where(Execution.status == "pending", Execution.created_at < threshold)
            .order_by(Execution.created_at.asc())
        )
        return list(result.scalars().all())
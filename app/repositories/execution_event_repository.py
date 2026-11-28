from typing import Mapping, Optional

from sqlalchemy import and_, func, or_, select, union_all
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.cache.event_notifier import note_conversation
from app.core.event_payload_sanitizer import sanitize_event_payload
from app.domain.conversations.models import (
    Execution,
    ExecutionEvent,
    ExecutionEventArchive,
)

# append() serializes on the execution row, so it only ever loses the race
# for a sequence to a writer that does not go through append() (an
# explicit-sequence add_idempotent). This bounds how often it re-reads
# the next sequence in that case.
_APPEND_MAX_ATTEMPTS = 5

_EVENT_COLUMNS = ("event_id", "execution_id", "sequence", "event_type", "payload", "created_at")


def _event_log():
    """The complete event log: live rows UNION ALL archived rows, mapped
    onto ExecutionEvent so callers cannot tell them apart. Archiving moves
    an execution's rows atomically and keeps event_id/sequence, so the two
    halves never overlap. PostgreSQL pushes each WHERE down into both
    branches, so an unarchived execution costs one extra (empty) index
    probe on the archive's (execution_id, sequence) key."""
    log = union_all(
        select(*(getattr(ExecutionEvent, c) for c in _EVENT_COLUMNS)),
        select(*(getattr(ExecutionEventArchive, c) for c in _EVENT_COLUMNS)),
    ).subquery("execution_event_log")
    return aliased(ExecutionEvent, log, adapt_on_names=True)

class ExecutionEventRepository:
    """Persistence for the ordered, durable event log of an execution.

    Every write path sanitizes the payload (see
    app/core/event_payload_sanitizer.py), so no caller can persist a
    credential or an internal prompt by forgetting to do so itself.
    """

    def __init__(self, session: AsyncSession):
        self._session = session

    async def append(self, execution_id: int, event_type: str, payload: dict) -> int:
        """Appends an event at the next free sequence and returns that
        sequence. This is the write path for anything that happens
        "next" in an execution.

        Appends to one execution are serialized by a row lock on the
        execution (held until the caller's transaction ends), and the
        sequence is max + 1 read under that lock. Concurrent writers --
        the owning worker and the stale-execution reaper, say -- therefore
        queue up instead of computing the same number: an appended event
        is never dropped, and sequence order equals commit order. That
        is what lets a reader resume from "sequence > N" without missing
        an event that was committed late.

        FOR NO KEY UPDATE is enough to exclude other appenders and does
        not block the FK check of an unrelated insert. The lock is the
        same row the worker's claim / the reaper already lock in the
        same transaction, so it adds no new lock ordering.
        """
        locked = (
            await self._session.execute(
                select(Execution.conversation_id, Execution.events_archived_at)
                .where(Execution.id == execution_id)
                .with_for_update(key_share=True)
            )
        ).one_or_none()
        conversation_id = locked.conversation_id if locked else None
        next_sequence = (
            select(func.coalesce(func.max(ExecutionEvent.sequence), 0) + 1)
            .where(ExecutionEvent.execution_id == execution_id)
            .scalar_subquery()
        )
        if locked is not None and locked.events_archived_at is not None:
            # A (very) late write to an archived execution continues after
            # the archived sequences instead of reusing number 1.
            log = _event_log()
            next_sequence = (
                select(func.coalesce(func.max(log.sequence), 0) + 1)
                .where(log.execution_id == execution_id)
                .scalar_subquery()
            )
        stmt = (
            pg_insert(ExecutionEvent)
            .values(
                execution_id=execution_id,
                sequence=next_sequence,
                event_type=event_type,
                payload=sanitize_event_payload(event_type, payload),
            )
            .on_conflict_do_nothing(index_elements=["execution_id", "sequence"])
            .returning(ExecutionEvent.sequence)
        )
        # ON CONFLICT DO NOTHING + retry covers a writer that inserted an
        # explicit sequence without taking the lock: its row becomes
        # visible to the next statement and max + 1 moves past it.
        for _ in range(_APPEND_MAX_ATTEMPTS):
            sequence = (await self._session.execute(stmt)).scalar_one_or_none()
            if sequence is not None:
                note_conversation(self._session, conversation_id)
                return sequence
        raise RuntimeError(
            f"could not allocate an event sequence for execution {execution_id}"
        )

    async def add(
        self,
        execution_id: int,
        sequence: int,
        event_type: str,
        payload: dict,
    ) -> ExecutionEvent:
        event = ExecutionEvent(
            execution_id=execution_id,
            sequence=sequence,
            event_type=event_type,
            payload=sanitize_event_payload(event_type, payload),
        )
        self._session.add(event)
        await self._session.flush()
        await self._note(execution_id)
        return event

    async def add_idempotent(
        self,
        execution_id: int,
        sequence: int,
        event_type: str,
        payload: dict,
    ) -> bool:
        """Atomically add an event if the sequence doesn't already exist.
        Returns True if this call inserted the event, False if it already existed."""
        stmt = (
            pg_insert(ExecutionEvent)
            .values(
                execution_id=execution_id,
                sequence=sequence,
                event_type=event_type,
                payload=sanitize_event_payload(event_type, payload),
            )
            .on_conflict_do_nothing(
                index_elements=["execution_id", "sequence"]
            )
        )
        result = await self._session.execute(stmt)
        if result.rowcount == 1:
            await self._note(execution_id)
            return True
        return False

    async def _note(self, execution_id: int) -> None:
        """Announce (after commit) that this execution's conversation has a
        new event, so its SSE streams wake up (app/cache/event_notifier.py)."""
        conversation_id = (
            await self._session.execute(
                select(Execution.conversation_id).where(Execution.id == execution_id)
            )
        ).scalar_one_or_none()
        note_conversation(self._session, conversation_id)

    async def get_by_execution_and_sequence(
        self, execution_id: int, sequence: int
    ) -> Optional[ExecutionEvent]:
        ev = _event_log()
        result = await self._session.execute(
            select(ev).where(
                ev.execution_id == execution_id,
                ev.sequence == sequence,
            )
        )
        return result.scalar_one_or_none()

    async def get_max_sequence(self, execution_id: int) -> int:
        ev = _event_log()
        result = await self._session.execute(
            select(func.coalesce(func.max(ev.sequence), 0)).where(
                ev.execution_id == execution_id
            )
        )
        return result.scalar_one()

    async def get_events_after_sequence(
        self, execution_id: int, sequence: int, limit: int = 100
    ) -> list[ExecutionEvent]:
        ev = _event_log()
        result = await self._session.execute(
            select(ev)
            .where(
                ev.execution_id == execution_id,
                ev.sequence > sequence,
            )
            .order_by(ev.sequence.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def get_all_events(self, execution_id: int) -> list[ExecutionEvent]:
        ev = _event_log()
        result = await self._session.execute(
            select(ev)
            .where(ev.execution_id == execution_id)
            .order_by(ev.sequence.asc())
        )
        return list(result.scalars().all())

    async def get_events_by_type(
        self, execution_id: int, event_type: str
    ) -> list[ExecutionEvent]:
        ev = _event_log()
        result = await self._session.execute(
            select(ev)
            .where(
                ev.execution_id == execution_id,
                ev.event_type == event_type,
            )
            .order_by(ev.sequence.asc())
        )
        return list(result.scalars().all())

    async def count_events(self, execution_id: int) -> int:
        ev = _event_log()
        result = await self._session.execute(
            select(func.count(ev.event_id)).where(
                ev.execution_id == execution_id
            )
        )
        return result.scalar_one()

    async def list_owned_page(
        self, execution_id: int, user_id: int, after_sequence: int, limit: int
    ) -> list[ExecutionEvent]:
        """One page of an execution's events in sequence order, ONLY if
        the execution belongs to user_id. Ownership is part of the query
        (IDOR guard), so there is no way to read another user's events
        through this method even if a caller skips its own check."""
        ev = _event_log()
        result = await self._session.execute(
            select(ev)
            .join(Execution, Execution.id == ev.execution_id)
            .where(
                ev.execution_id == execution_id,
                Execution.user_id == user_id,
                ev.sequence > after_sequence,
            )
            .order_by(ev.sequence.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def list_after_cursors(
        self, cursors: Mapping[int, int], limit: int
    ) -> list[ExecutionEvent]:
        """Events beyond a per-execution cursor ({execution_id: last seen
        sequence}), ordered by execution then sequence, capped by
        ``limit``. The caller is responsible for only passing execution
        ids it has already authorized (see
        ExecutionRepository.list_for_stream)."""
        ev = _event_log()
        if not cursors:
            return []
        result = await self._session.execute(
            select(ev)
            .where(
                or_(
                    *(
                        and_(
                            ev.execution_id == execution_id,
                            ev.sequence > sequence,
                        )
                        for execution_id, sequence in cursors.items()
                    )
                )
            )
            .order_by(ev.execution_id.asc(), ev.sequence.asc())
            .limit(limit)
        )
        return list(result.scalars().all())

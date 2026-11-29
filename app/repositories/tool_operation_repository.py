"""Persistence of tool-operation idempotency records (app/tools/idempotency.py).

Every state change is a single conditional UPDATE (compare-and-set on the
status and the fencing attempt), so concurrent workers -- a duplicate
dispatch, a zombie attempt and its successor -- can never both win the same
transition. Timestamps use the database clock.
"""
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.tool_operations.models import OperationStatus, ToolOperation, ToolOperationDecision

_S = OperationStatus


@dataclass(frozen=True)
class OperationRow:
    """A plain snapshot of one row (no ORM identity, safe across sessions)."""

    id: int
    user_id: int
    execution_id: int | None
    workflow_run_id: int | None
    operation_key: str
    status: str
    attempt: int
    executor_attempt: int | None
    tries: int
    tool_id: str
    reference: dict | None
    result_sealed: str | None
    error: str | None
    # Seconds since the current execution started (database clock).
    running_for: float | None


_COLUMNS = (
    ToolOperation.id, ToolOperation.user_id, ToolOperation.execution_id, ToolOperation.workflow_run_id,
    ToolOperation.operation_key, ToolOperation.status, ToolOperation.attempt, ToolOperation.executor_attempt,
    ToolOperation.tries, ToolOperation.tool_id, ToolOperation.reference, ToolOperation.result_sealed, ToolOperation.error,
    func.extract("epoch", func.now() - ToolOperation.started_at).label("running_for"),
)


def _row(found) -> OperationRow | None:
    if found is None:
        return None
    data = dict(found._mapping)
    if data["running_for"] is not None:
        data["running_for"] = float(data["running_for"])
    return OperationRow(**data)


class ToolOperationRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def get_by_key(self, operation_key: str) -> OperationRow | None:
        result = await self._session.execute(select(*_COLUMNS).where(ToolOperation.operation_key == operation_key))
        return _row(result.one_or_none())

    async def insert_pending(self, **values) -> bool:
        """Records the operation's intent. False when the key already exists
        (a concurrent or earlier dispatch of the same operation won)."""
        statement = (
            insert(ToolOperation)
            .values(status=_S.pending.value, **values)
            .on_conflict_do_nothing(index_elements=[ToolOperation.operation_key])
            .returning(ToolOperation.id)
        )
        return (await self._session.execute(statement)).scalar_one_or_none() is not None

    async def start(
        self, operation_id: int, attempt: int, *, from_statuses: tuple[str, ...], stale_after: float = 0.0
    ) -> bool:
        """pending/failed (or, for a takeover, an ``executing`` row whose
        call has been running longer than ``stale_after`` seconds) ->
        executing under ``attempt``. Never steals from a newer attempt or
        from a call that may still be in flight."""
        conditions = [ToolOperation.id == operation_id, ToolOperation.status.in_(from_statuses),
                      ToolOperation.attempt <= attempt]
        if _S.executing.value in from_statuses:
            conditions.append(
                (ToolOperation.status != _S.executing.value)
                | (ToolOperation.started_at < func.now() - func.make_interval(0, 0, 0, 0, 0, 0, stale_after))
            )
        result = await self._session.execute(
            update(ToolOperation)
            .where(*conditions)
            .values(status=_S.executing.value, attempt=attempt, executor_attempt=attempt,
                    tries=ToolOperation.tries + 1, started_at=func.now(), finished_at=None, error=None)
            .returning(ToolOperation.id)
        )
        return result.scalar_one_or_none() is not None

    async def set_reference(self, operation_id: int, executor_attempt: int, reference: dict) -> bool:
        result = await self._session.execute(
            update(ToolOperation)
            .where(ToolOperation.id == operation_id, ToolOperation.executor_attempt == executor_attempt,
                   ToolOperation.status == _S.executing.value)
            .values(reference=reference)
            .returning(ToolOperation.id)
        )
        return result.scalar_one_or_none() is not None

    async def finish(
        self, operation_id: int, executor_attempt: int, status: str, *,
        result_sealed: str | None = None, error: str | None = None,
    ) -> bool:
        """Records what the call that ``executor_attempt`` made actually did.
        Also accepted after a successor marked the row ``uncertain``: the
        caller that performed the effect knows the truth better."""
        result = await self._session.execute(
            update(ToolOperation)
            .where(ToolOperation.id == operation_id, ToolOperation.executor_attempt == executor_attempt,
                   ToolOperation.status.in_((_S.executing.value, _S.uncertain.value)))
            .values(status=status, result_sealed=result_sealed, error=error, finished_at=func.now(),
                    **({"uncertain_at": func.now()} if status == _S.uncertain.value else {}))
            .returning(ToolOperation.id)
        )
        return result.scalar_one_or_none() is not None

    async def mark_uncertain(self, operation_id: int, attempt: int, error: str) -> bool:
        """An interrupted ``executing`` row (from ``attempt`` or older) whose
        outcome nobody can establish."""
        result = await self._session.execute(
            update(ToolOperation)
            .where(ToolOperation.id == operation_id, ToolOperation.status == _S.executing.value,
                   ToolOperation.attempt <= attempt)
            .values(status=_S.uncertain.value, attempt=attempt, error=error[:500], finished_at=func.now(),
                    uncertain_at=func.now())
            .returning(ToolOperation.id)
        )
        return result.scalar_one_or_none() is not None

    async def settle(
        self, operation_id: int, *, from_statuses: tuple[str, ...], status: str, resolution: str,
        result_sealed: str | None = None, error: str | None = None, user_id: int | None = None,
        tries: int | None = None,
    ) -> bool:
        """Reconciliation: an executing/uncertain row whose real outcome was
        established (by the tool, or by its owner when ``user_id`` is given).
        ``tries`` pins the uncertainty episode the decision was made about."""
        conditions = [ToolOperation.id == operation_id, ToolOperation.status.in_(from_statuses)]
        if user_id is not None:
            conditions.append(ToolOperation.user_id == user_id)
        if tries is not None:
            conditions.append(ToolOperation.tries == tries)
        result = await self._session.execute(
            update(ToolOperation)
            .where(*conditions)
            .values(status=status, resolution=resolution, result_sealed=result_sealed,
                    error=error[:500] if error else None, finished_at=func.now())
            .returning(ToolOperation.id)
        )
        return result.scalar_one_or_none() is not None

    async def get_owned(self, operation_id: int, user_id: int) -> ToolOperation | None:
        result = await self._session.execute(
            select(ToolOperation)
            .where(ToolOperation.id == operation_id, ToolOperation.user_id == user_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def list_page(
        self, user_id: int, *, status: str | None, workflow_run_id: int | None,
        execution_id: int | None, before_id: int | None, limit: int,
    ) -> list[ToolOperation]:
        statement = select(ToolOperation).where(ToolOperation.user_id == user_id)
        if status is not None:
            statement = statement.where(ToolOperation.status == status)
        if workflow_run_id is not None:
            statement = statement.where(ToolOperation.workflow_run_id == workflow_run_id)
        if execution_id is not None:
            statement = statement.where(ToolOperation.execution_id == execution_id)
        if before_id is not None:
            statement = statement.where(ToolOperation.id < before_id)
        result = await self._session.execute(statement.order_by(ToolOperation.id.desc()).limit(limit))
        return list(result.scalars())

    async def count_for_run(self, workflow_run_id: int, status: str) -> int:
        result = await self._session.execute(
            select(func.count()).select_from(ToolOperation)
            .where(ToolOperation.workflow_run_id == workflow_run_id, ToolOperation.status == status)
        )
        return int(result.scalar_one())

    # --- uncertainty notifications and decisions --------------------------------

    async def claim_notice(self, operation_id: int):
        """Claims the right to notify the owner about the CURRENT uncertainty
        episode: at most one caller per (operation, tries) ever wins, so
        duplicate events (re-dispatches, retries, concurrent workers) notify
        once. Returns (user_id, tool_id, workflow_run_id, execution_id) or None."""
        result = await self._session.execute(
            update(ToolOperation)
            .where(ToolOperation.id == operation_id, ToolOperation.status == _S.uncertain.value,
                   ToolOperation.notified_tries.is_distinct_from(ToolOperation.tries))
            .values(notified_tries=ToolOperation.tries)
            .returning(ToolOperation.user_id, ToolOperation.tool_id, ToolOperation.workflow_run_id,
                       ToolOperation.execution_id)
        )
        return result.one_or_none()

    async def hold_uncertain(self, operation_id: int, user_id: int, tries: int) -> bool:
        """Row-locks an owned operation that is still uncertain in episode
        ``tries`` (until the transaction ends), so a non-final decision is
        serialized against a concurrent final one."""
        result = await self._session.execute(
            update(ToolOperation)
            .where(ToolOperation.id == operation_id, ToolOperation.user_id == user_id,
                   ToolOperation.status == _S.uncertain.value, ToolOperation.tries == tries)
            .values(updated_at=func.now())
            .returning(ToolOperation.id)
        )
        return result.scalar_one_or_none() is not None

    async def add_decision(self, **values) -> ToolOperationDecision:
        decision = ToolOperationDecision(**values)
        self._session.add(decision)
        await self._session.flush()
        return decision

    async def decision_by_request_key(self, operation_id: int, request_key: str) -> ToolOperationDecision | None:
        result = await self._session.execute(
            select(ToolOperationDecision).where(ToolOperationDecision.operation_id == operation_id,
                                                ToolOperationDecision.request_key == request_key)
        )
        return result.scalar_one_or_none()

    async def decisions(self, operation_id: int) -> list[ToolOperationDecision]:
        result = await self._session.execute(
            select(ToolOperationDecision).where(ToolOperationDecision.operation_id == operation_id)
            .order_by(ToolOperationDecision.id)
        )
        return list(result.scalars())

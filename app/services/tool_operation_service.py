"""Owner-facing view and reconciliation of tool-operation records
(app/tools/idempotency.py).

An ``uncertain`` operation is one the platform cannot prove did or did not
take effect; it is never repeated automatically. Two things can settle it:

* **Verification** (``reconcile``): the tool asks the external system what
  happened -- a browser action's own record, a provider's request lookup,
  a sandbox's state -- using the original (sealed) arguments and the
  reference the call recorded. It never re-executes the call. When the
  external system cannot establish the outcome, an ``unresolved`` decision
  is recorded and the operation stays uncertain.
* **The owner's assertion** (``resolve``): ``confirmed_applied`` /
  ``confirmed_not_applied`` settle it as ``owner_confirmed`` (never shown
  as verified); ``unresolved`` records that the owner could not tell yet.

Every decision is appended to ``tool_operation_decisions``. Settling is a
compare-and-set on (status = uncertain, tries = the episode seen), and the
database allows one final decision per episode, so concurrent or
conflicting resolutions cannot both win. A retried request carrying the
same Idempotency-Key gets the first answer back. A final decision is
irreversible: there is no correction workflow.

Only the owner sees or settles a record; anyone else gets 404.
"""
import asyncio
from dataclasses import dataclass

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.event_payload_sanitizer import sanitize_event_payload
from app.core.exceptions import ConflictError, NotFoundError
from app.core.logging import get_logger
from app.domain.tool_operations.models import (
    DecisionActor,
    DecisionOutcome,
    OperationStatus,
    ToolOperation,
    ToolOperationDecision,
)
from app.marketplace.secret_box import seal
from app.repositories.tool_operation_repository import ToolOperationRepository
from app.schemas.tool_operations import (
    ToolOperationDecisionResponse,
    ToolOperationDetailResponse,
    ToolOperationResponse,
)
from app.tools.base import Tool, ToolContext, ToolExecutionError
from app.tools.idempotency import RESULT_PURPOSE, unseal_arguments

logger = get_logger(__name__)

_CONFIRMED_RESULT = (
    "This action was carried out by an earlier attempt; the user confirmed that it took effect. "
    "It was not repeated."
)
_VERIFIED = ("reconciled", "reconciled_not_executed")
_OWNER = ("user_confirmed_completed", "user_confirmed_not_executed")
_S = OperationStatus


def _lookup_tool(tool_id: str) -> Tool | None:
    from app.tools.registry import ToolRegistry  # deferred: the registry imports every tool

    return ToolRegistry().get(tool_id)


def _can_reconcile(tool: Tool | None) -> bool:
    return tool is not None and type(tool).reconcile is not Tool.reconcile


def resolution_kind(resolution: str | None) -> str | None:
    if resolution in _VERIFIED:
        return "verified"
    if resolution in _OWNER:
        return "owner_confirmed"
    return None


def _base_fields(operation: ToolOperation) -> dict:
    return dict(
        id=operation.id, workflow_run_id=operation.workflow_run_id, execution_id=operation.execution_id,
        step_key=operation.step_key, tool_id=operation.tool_id, status=operation.status,
        side_effect=operation.side_effect, provider_idempotent=operation.provider_idempotent,
        tries=operation.tries, summary=sanitize_event_payload("tool_operation", operation.summary or {}),
        error=operation.error, resolution=operation.resolution,
        resolution_kind=resolution_kind(operation.resolution), has_result=operation.result_sealed is not None,
        reconcilable=(operation.status == _S.uncertain.value and operation.arguments_sealed is not None
                      and _can_reconcile(_lookup_tool(operation.tool_id))),
        created_at=operation.created_at, started_at=operation.started_at, finished_at=operation.finished_at,
        uncertain_at=operation.uncertain_at,
    )


def to_response(operation: ToolOperation) -> ToolOperationResponse:
    return ToolOperationResponse(**_base_fields(operation))


def to_detail(operation: ToolOperation, decisions: list[ToolOperationDecision]) -> ToolOperationDetailResponse:
    return ToolOperationDetailResponse(
        **_base_fields(operation),
        reference=sanitize_event_payload("tool_operation", operation.reference) if operation.reference else None,
        decisions=[
            ToolOperationDecisionResponse(
                id=d.id, actor=d.actor, outcome=d.outcome, verified=d.verified, episode=d.episode,
                evidence=sanitize_event_payload("tool_operation", d.evidence or {}), note=d.note,
                created_at=d.created_at,
            )
            for d in decisions
        ],
    )


@dataclass
class DecisionResult:
    operation: ToolOperation
    decisions: list[ToolOperationDecision]
    decision: ToolOperationDecision
    # True when this was a retried request answered from the first one
    # (nothing new was recorded; no audit entry is due).
    replayed: bool = False


class ToolOperationService:
    def __init__(self, session: AsyncSession):
        self._session = session
        self._repo = ToolOperationRepository(session)

    async def list_page(self, user_id: int, **filters) -> list[ToolOperation]:
        return await self._repo.list_page(user_id, **filters)

    async def _owned(self, operation_id: int, user_id: int) -> ToolOperation:
        operation = await self._repo.get_owned(operation_id, user_id)
        if operation is None:
            raise NotFoundError("Operation not found")
        return operation

    async def detail(self, operation_id: int, user_id: int) -> tuple[ToolOperation, list[ToolOperationDecision]]:
        operation = await self._owned(operation_id, user_id)
        return operation, await self._repo.decisions(operation.id)

    async def _replay(self, operation: ToolOperation, request_key: str | None, actor: str,
                      outcome: str | None) -> DecisionResult | None:
        """The earlier answer to a retried request (same Idempotency-Key), or
        None. A key reused for a different decision is a client error."""
        if not request_key:
            return None
        earlier = await self._repo.decision_by_request_key(operation.id, request_key)
        if earlier is None:
            return None
        if earlier.actor != actor or (outcome is not None and earlier.outcome != outcome):
            raise ConflictError("This Idempotency-Key was already used for a different decision")
        operation = await self._owned(operation.id, operation.user_id)
        return DecisionResult(operation, await self._repo.decisions(operation.id), earlier, replayed=True)

    async def _finish(self, operation_id: int, user_id: int, decision: ToolOperationDecision) -> DecisionResult:
        operation = await self._owned(operation_id, user_id)
        return DecisionResult(operation, await self._repo.decisions(operation_id), decision)

    async def resolve(self, operation_id: int, user_id: int, outcome: str, *, note: str | None = None,
                      request_key: str | None = None) -> DecisionResult:
        """The owner's decision. ``outcome``: confirmed_applied |
        confirmed_not_applied | unresolved."""
        operation = await self._owned(operation_id, user_id)
        recorded = {"confirmed_applied": DecisionOutcome.applied.value,
                    "confirmed_not_applied": DecisionOutcome.not_applied.value,
                    "unresolved": DecisionOutcome.unresolved.value}[outcome]
        replay = await self._replay(operation, request_key, DecisionActor.owner.value, recorded)
        if replay is not None:
            return replay
        if operation.status != _S.uncertain.value:
            raise ConflictError("Only an operation whose outcome is uncertain can be resolved; "
                                f"this one is {operation.status}")
        episode = operation.tries
        if recorded == DecisionOutcome.unresolved.value:
            claimed = await self._repo.hold_uncertain(operation_id, user_id, episode)
        elif recorded == DecisionOutcome.applied.value:
            claimed = await self._repo.settle(
                operation_id, from_statuses=(_S.uncertain.value,), user_id=user_id, tries=episode,
                status=_S.completed.value, resolution="user_confirmed_completed",
                result_sealed=seal(get_settings(), {"r": _CONFIRMED_RESULT}, purpose=RESULT_PURPOSE),
            )
        else:
            claimed = await self._repo.settle(
                operation_id, from_statuses=(_S.uncertain.value,), user_id=user_id, tries=episode,
                status=_S.failed.value, resolution="user_confirmed_not_executed",
                error="The user confirmed that this action did not take effect.",
            )
        if not claimed:
            # Lost a race: a concurrent request (perhaps this same one,
            # retried) or the platform's reconciliation settled it first.
            await self._session.rollback()
            operation = await self._owned(operation_id, user_id)
            replay = await self._replay(operation, request_key, DecisionActor.owner.value, recorded)
            if replay is not None:
                return replay
            raise ConflictError("This operation was resolved by another decision in the meantime")
        decision = await self._add_decision(
            operation_id=operation_id, user_id=user_id, actor=DecisionActor.owner.value, outcome=recorded,
            verified=False, episode=episode, evidence={}, note=note, request_key=request_key,
        )
        return await self._finish(operation_id, user_id, decision)

    async def _add_decision(self, **values) -> ToolOperationDecision:
        try:
            async with self._session.begin_nested():
                return await self._repo.add_decision(**values)
        except IntegrityError as exc:
            # The partial unique indexes: a second final decision for the
            # episode, or a concurrent duplicate request key.
            raise ConflictError("This operation was resolved by another decision in the meantime") from exc

    async def reconcile(self, operation_id: int, user_id: int, *, request_key: str | None = None) -> DecisionResult:
        """Asks the external system what the uncertain call did, through the
        tool's own reconciliation. Never re-executes the call. Records a
        verified decision when the outcome is established, otherwise an
        unresolved one (the operation stays uncertain)."""
        operation = await self._owned(operation_id, user_id)
        replay = await self._replay(operation, request_key, DecisionActor.reconciliation.value, None)
        if replay is not None:
            return replay
        if operation.status != _S.uncertain.value:
            raise ConflictError("Only an operation whose outcome is uncertain can be reconciled; "
                                f"this one is {operation.status}")
        episode, tool_id, reference = operation.tries, operation.tool_id, operation.reference
        tool = _lookup_tool(tool_id)
        original = unseal_arguments(operation.arguments_sealed)
        evidence: dict = {"method": "tool_reconcile", "trigger": "owner", "reference": reference}
        verdict: str | None = None
        found: str | None = None
        if not _can_reconcile(tool):
            evidence["reason"] = "This tool has no way to check the external system for the outcome."
        elif original is None:
            evidence["reason"] = "The original call is not available for inspection (recorded before it was kept)."
        else:
            arguments, ctx = original
            # The owner always comes from the row, never from the sealed context.
            context = ToolContext(user_id=operation.user_id, **{k: v for k, v in ctx.items() if v is not None})
            # Release the read transaction: the tool opens its own sessions
            # and may wait on the external system.
            await self._session.commit()
            timeout = get_settings().tool_operation_reconcile_timeout_seconds
            try:
                found = await asyncio.wait_for(tool.reconcile(arguments, context, reference), timeout=timeout)
                verdict = DecisionOutcome.applied.value if found is not None else None
                if found is None:
                    evidence["reason"] = "The external system could not establish whether the action took effect."
            except ToolExecutionError as exc:
                verdict = DecisionOutcome.not_applied.value
                evidence["detail"] = str(exc)[:300]
            except asyncio.TimeoutError:
                evidence["reason"] = f"The external system did not answer within {timeout:g} seconds."
            except Exception:  # noqa: BLE001 - an unknown failure leaves the outcome unknown
                logger.warning("tool_operation_owner_reconcile_error", exc_info=True,
                               extra={"operation_id": operation_id, "tool_id": tool_id})
                evidence["reason"] = "Checking the external system failed."

        if verdict == DecisionOutcome.applied.value:
            evidence["result_excerpt"] = (found or "")[:300]
            claimed = await self._repo.settle(
                operation_id, from_statuses=(_S.uncertain.value,), user_id=user_id, tries=episode,
                status=_S.completed.value, resolution="reconciled",
                result_sealed=seal(get_settings(), {"r": (found or "")[:100_000]}, purpose=RESULT_PURPOSE),
            )
        elif verdict == DecisionOutcome.not_applied.value:
            claimed = await self._repo.settle(
                operation_id, from_statuses=(_S.uncertain.value,), user_id=user_id, tries=episode,
                status=_S.failed.value, resolution="reconciled_not_executed", error=evidence["detail"],
            )
        else:
            claimed = await self._repo.hold_uncertain(operation_id, user_id, episode)
        if not claimed:
            await self._session.rollback()
            operation = await self._owned(operation_id, user_id)
            replay = await self._replay(operation, request_key, DecisionActor.reconciliation.value, None)
            if replay is not None:
                return replay
            raise ConflictError("This operation was resolved by another decision in the meantime")
        decision = await self._add_decision(
            operation_id=operation_id, user_id=user_id, actor=DecisionActor.reconciliation.value,
            outcome=verdict or DecisionOutcome.unresolved.value, verified=verdict is not None, episode=episode,
            evidence=evidence, note=None, request_key=request_key,
        )
        return await self._finish(operation_id, user_id, decision)

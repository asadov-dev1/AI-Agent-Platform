"""Durable tool-level idempotency for side-effecting tool calls.

The problem: a goal step or chat execution that is interrupted (worker
death, lost lease), retried (provider error), recovered under a new fencing
token or dispatched twice runs its agent again, and the agent asks for the
same tool calls again. Without a record, every completed side effect (an
HTTP POST, a form submission, a sandbox run, a file edit) would happen
again.

The ledger (``tool_operations``, one row per operation) is consulted by
``ToolExecutor`` for every call whose tool declares a side effect
(``Tool.side_effect_for``). Read-only tools never touch it.

Operation identity -- the key is derived, never random:

    sha256(v1 | user | scope (workflow run or execution) | step | tool |
           sha256(canonical arguments) | ordinal)

``ordinal`` counts identical (tool, arguments) calls within one pass of a
step, so a deliberate second identical call is a second operation, while
the same pass re-run after an interruption maps onto the same keys. A
re-run whose model chooses DIFFERENT arguments is, honestly, a different
operation: the ledger deduplicates operations, not intentions.

Lifecycle of one row: ``pending`` (intent committed, nothing done) ->
``executing`` (committed immediately before the tool is called) ->
``completed`` (result sealed and stored) | ``failed`` (the tool reported a
definite failure; may run again) | ``uncertain`` (nobody knows).

What a later dispatch of the same key does:

* completed -> returns the stored result; the tool is not called and no
  approval is asked (nothing runs).
* failed / pending -> runs it again (through the normal approval gate).
* executing, still within the call's time bound -> waits for it.
* executing, past it (the executor died or lost its connection after, or
  before, performing the effect):
    - ``repeatable`` tools (same call, same end state) run again;
    - calls with a provider-native idempotency key are re-sent with the
      SAME key, so the provider deduplicates them;
    - otherwise the tool's ``reconcile`` inspects the recorded reference /
      target state; if it cannot tell, the row becomes ``uncertain``.
* uncertain -> reconciliation is tried again; if still unknown, the call is
  NOT executed and the agent is told so. Only reconciliation (the tool's,
  or the owner's decision through ``POST /api/v1/tool-operations/{id}/resolve``)
  releases it. The owner is notified once per uncertainty episode
  (``announce_uncertain``); every reconciliation that establishes the
  outcome is recorded as a ``verified`` decision
  (``tool_operation_decisions``), distinct from an owner's assertion.

This does not, and cannot, give exactly-once execution for arbitrary
external systems: an external call without provider idempotency or a
reconciliation path is at-most-once after an interruption (it becomes
``uncertain`` rather than being repeated), and the window between the
effect and the result write is closed only by reconciliation.

Security: keys include the owner and the scope, every read checks both, and
rows are listed/resolved only by their owner. Arguments are stored only as
a digest plus a redacted, size-capped summary; results are sealed with an
application key (purpose ``tool-operation-result``).
"""
import asyncio
import contextvars
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.redaction import redact_value
from app.database.session import new_worker_session_context
from app.domain.tool_operations.models import OperationStatus
from app.marketplace.secret_box import SecretBoxError, seal, unseal
from app.repositories.tool_operation_repository import OperationRow, ToolOperationRepository
from app.tools.base import SideEffect, Tool, ToolContext, ToolExecutionError

logger = get_logger(__name__)

RESULT_PURPOSE = "tool-operation-result"
ARGUMENTS_PURPOSE = "tool-operation-arguments"
NOTIFICATION_KIND = "tool_operation.uncertain"
_KEY_VERSION = "v1"
_MAX_RESULT_CHARS = 100_000
_MAX_SUMMARY_CHARS = 2_000
# Extra time past a call's own timeout before it is presumed lost.
TAKEOVER_GRACE_SECONDS = 5.0
_POLL_SECONDS = 0.25
_WRITE_RETRIES = 3

_S = OperationStatus


def arguments_digest(arguments: dict[str, Any]) -> str:
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class OperationScope:
    """Who and what the operations belong to: taken from the run/execution
    rows by the worker, never from model output. ``attempt`` is the scope's
    fencing token (run.attempt / execution.recovery_count)."""

    user_id: int
    attempt: int
    workflow_run_id: int | None = None
    execution_id: int | None = None

    def __post_init__(self) -> None:
        if (self.workflow_run_id is None) == (self.execution_id is None):
            raise ValueError("an operation scope is exactly one workflow run or one execution")

    @property
    def label(self) -> str:
        return f"run:{self.workflow_run_id}" if self.workflow_run_id is not None else f"exec:{self.execution_id}"


@dataclass(frozen=True)
class _Operation:
    key: str
    digest: str
    ordinal: int
    tool_id: str


@dataclass
class OperationOutcome:
    """What the ledger decided for one call (returned to the executor)."""

    success: bool
    output: str
    status: str
    operation_id: int | None = None
    replayed: bool = False


# The operation a tool call is running under, so a tool can record a
# reference to its external effect mid-call (see record_operation_reference).
@dataclass(frozen=True)
class _Handle:
    operation_id: int
    attempt: int
    key: str


_CURRENT: contextvars.ContextVar[_Handle | None] = contextvars.ContextVar("tool_operation", default=None)


async def record_operation_reference(reference: dict[str, Any]) -> None:
    """Called by a tool once its external effect has an identity (a sandbox
    id, a browser action id), BEFORE waiting for it to finish. A later
    dispatch that finds the call interrupted passes this reference to
    ``Tool.reconcile`` instead of guessing. No-op outside a recorded call;
    never raises (a failure only weakens reconciliation)."""
    handle = _CURRENT.get()
    if handle is None:
        return
    try:
        async with new_worker_session_context() as session:
            await ToolOperationRepository(session).set_reference(handle.operation_id, handle.attempt, reference)
            await session.commit()
    except Exception:  # noqa: BLE001
        logger.error("tool_operation_reference_failed", exc_info=True, extra={"operation_id": handle.operation_id})


def current_operation_key() -> str | None:
    """The stable key of the recorded call running now (None outside one).
    A tool may send it to a provider that records request ids, so the
    request can later be looked up (``Tool.reconcile``)."""
    handle = _CURRENT.get()
    return handle.key if handle is not None else None


# Context fields a later reconciliation needs to address the same external
# state. All are ids the worker took from its own rows; the owner is never
# taken from here (always the operation's user_id).
_CONTEXT_FIELDS = ("project_id", "conversation_id", "execution_id", "code_task_id", "agent_id", "browser_scope")


def seal_arguments(arguments: dict[str, Any], context: ToolContext | None) -> str | None:
    """Original arguments + call context, sealed with the application key.
    None if they cannot be serialized (reconciliation later then reports
    that the original call cannot be inspected)."""
    ctx = {name: getattr(context, name, None) for name in _CONTEXT_FIELDS} if context is not None else {}
    try:
        return seal(get_settings(), {"args": arguments, "ctx": ctx}, purpose=ARGUMENTS_PURPOSE)
    except (TypeError, ValueError):
        logger.warning("tool_operation_arguments_not_sealed")
        return None


def unseal_arguments(sealed: str | None) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if not sealed:
        return None
    try:
        data = unseal(get_settings(), sealed, purpose=ARGUMENTS_PURPOSE)
        return dict(data["args"]), dict(data.get("ctx") or {})
    except (SecretBoxError, KeyError, TypeError, ValueError):
        logger.error("tool_operation_arguments_unreadable")
        return None


async def announce_uncertain(operation_id: int) -> None:
    """Tells the owner that an operation became uncertain -- once per
    uncertainty episode, however many times this is called (re-dispatches,
    retries and concurrent workers all call it): the claim is a single
    compare-and-set on ``notified_tries`` in the same transaction as the
    notification. Delivery goes through the user's notification
    preferences (mute, quiet hours, hourly cap, email channel). Never raises."""
    from app.services.proactive_service import SmartNotifier

    try:
        async with new_worker_session_context() as session:
            claimed = await ToolOperationRepository(session).claim_notice(operation_id)
            if claimed is None:
                await session.rollback()
                return
            user_id, tool_id, run_id, execution_id = claimed
            where = f"goal/workflow run #{run_id}" if run_id is not None else f"chat execution #{execution_id}"
            await SmartNotifier(session).send(
                user_id, kind=NOTIFICATION_KIND, severity="warning",
                title=f"Check whether '{tool_id}' took effect",
                body=(f"An action by '{tool_id}' in {where} was interrupted, and the platform cannot tell whether "
                      "it took effect. It will not be repeated automatically. Check the external system, then "
                      "record the outcome under Control center > Uncertain actions."),
                resource_type="tool_operation", resource_id=operation_id,
            )
            await session.commit()
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - a notification failure must not change the call's outcome
        logger.error("tool_operation_notify_failed", exc_info=True, extra={"operation_id": operation_id})


def _summary(arguments: dict[str, Any]) -> dict[str, Any]:
    redacted = redact_value(arguments)
    text = json.dumps(redacted, default=str)
    if len(text) <= _MAX_SUMMARY_CHARS:
        return redacted
    return {"truncated": True, "keys": sorted(str(k) for k in arguments)[:30]}


def _note(seen: list[dict], operation_id: int, tool_id: str) -> None:
    if all(o["operation_id"] != operation_id for o in seen):
        seen.append({"operation_id": operation_id, "tool_id": tool_id})


def _verified_decision(row: OperationRow, outcome: str, evidence: dict) -> dict:
    """A decision row for an outcome the tool established against the
    external system (``verified``), as opposed to an owner assertion."""
    return {
        "operation_id": row.id, "user_id": row.user_id, "actor": "reconciliation", "outcome": outcome,
        "verified": True, "episode": row.tries,
        "evidence": {"method": "tool_reconcile", "trigger": "automatic", "reference": row.reference, **evidence},
    }


class _Stop(Exception):
    def __init__(self, outcome: OperationOutcome):
        self.outcome = outcome


@dataclass
class OperationLedger:
    """Idempotency bookkeeping for the tool calls of ONE step (or one chat
    execution). Holds the per-pass ordinal counters; ``restart()`` begins a
    new pass of the same step (a retry from the same prompt), so its calls
    map onto the keys of the pass that was interrupted."""

    scope: OperationScope
    step_key: str
    uncertain: list[dict] = field(default_factory=list)
    replayed: list[dict] = field(default_factory=list)
    _counts: dict[tuple[str, str], int] = field(default_factory=dict)

    def restart(self) -> None:
        self._counts.clear()

    def for_step(self, step_key: str) -> "OperationLedger":
        return OperationLedger(self.scope, step_key)

    def _prepare(self, tool_id: str, arguments: dict[str, Any]) -> _Operation:
        digest = arguments_digest(arguments)
        ordinal = self._counts.get((tool_id, digest), 0)
        self._counts[(tool_id, digest)] = ordinal + 1
        material = "|".join((
            _KEY_VERSION, str(self.scope.user_id), self.scope.label, self.step_key, tool_id, digest, str(ordinal),
        ))
        return _Operation(hashlib.sha256(material.encode()).hexdigest(), digest, ordinal, tool_id)

    # --- persistence helpers -------------------------------------------------

    async def _read(self, op: _Operation) -> OperationRow | None:
        async with new_worker_session_context() as session:
            row = await ToolOperationRepository(session).get_by_key(op.key)
        if row is not None and (
            row.user_id != self.scope.user_id
            or row.workflow_run_id != self.scope.workflow_run_id
            or row.execution_id != self.scope.execution_id
        ):
            # Unreachable unless sha256 collides or a row was forged: fail closed.
            logger.error("tool_operation_scope_mismatch", extra={"operation_id": row.id})
            raise _Stop(OperationOutcome(False, "This tool call conflicts with another operation and was not run.",
                                         "conflict"))
        return row

    async def _write(self, action: Callable[[ToolOperationRepository], Awaitable[bool]], what: str,
                     operation_id: int | None) -> bool | None:
        """Runs one conditional write in its own transaction, retrying
        transient failures. None = could not be written at all."""
        for attempt in range(_WRITE_RETRIES):
            try:
                async with new_worker_session_context() as session:
                    done = await action(ToolOperationRepository(session))
                    await session.commit()
                    return done
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.error("tool_operation_write_failed", exc_info=True,
                             extra={"operation_id": operation_id, "write": what, "try": attempt + 1})
                if attempt + 1 < _WRITE_RETRIES:
                    await asyncio.sleep(0.2 * (attempt + 1))
        return None

    def _seal(self, output: str) -> str:
        return seal(get_settings(), {"r": output[:_MAX_RESULT_CHARS]}, purpose=RESULT_PURPOSE)

    def _replay(self, row: OperationRow, tool_id: str) -> OperationOutcome:
        output = "This action already completed earlier; its stored result is no longer readable."
        if row.result_sealed is not None:
            try:
                output = unseal(get_settings(), row.result_sealed, purpose=RESULT_PURPOSE)["r"]
            except (SecretBoxError, KeyError, TypeError):
                logger.error("tool_operation_result_unreadable", extra={"operation_id": row.id})
        _note(self.replayed, row.id, tool_id)
        logger.info("tool_operation_replayed", extra={"operation_id": row.id, "tool_id": tool_id})
        return OperationOutcome(True, output, _S.completed.value, row.id, replayed=True)

    def _uncertain(self, row_id: int, tool_id: str, detail: str = "") -> OperationOutcome:
        _note(self.uncertain, row_id, tool_id)
        logger.warning("tool_operation_uncertain", extra={"operation_id": row_id, "tool_id": tool_id})
        return OperationOutcome(
            False,
            (f"{detail} " if detail else "")
            + f"The outcome of this action is UNCERTAIN (operation {row_id}): an earlier attempt may already have "
            "carried it out. It was not repeated and will not be repeated automatically; the user must confirm "
            "whether it took effect. Do not try to perform it another way; continue and report this.",
            _S.uncertain.value,
            row_id,
        )

    # --- reconciliation ------------------------------------------------------

    async def _reconcile(self, tool: Tool, arguments: dict, context: ToolContext | None,
                         row: OperationRow) -> str | None:
        """'completed' | 'not_executed' | None (still unknown). Settles the
        row accordingly."""
        try:
            found = await asyncio.wait_for(tool.reconcile(arguments, context, row.reference),
                                           timeout=max(tool.execution_timeout, 1.0))
        except ToolExecutionError as exc:
            reason = str(exc)

            async def not_executed(r: ToolOperationRepository) -> bool:
                done = await r.settle(row.id, from_statuses=(_S.executing.value, _S.uncertain.value),
                                      status=_S.failed.value, resolution="reconciled_not_executed", error=reason,
                                      tries=row.tries)
                if done:
                    await r.add_decision(**_verified_decision(row, "not_applied", {"detail": reason[:300]}))
                return done

            settled = await self._write(not_executed, "reconcile_failed", row.id)
            logger.info("tool_operation_reconciled", extra={"operation_id": row.id, "outcome": "not_executed"})
            return "not_executed" if settled else None
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - reconciliation failure leaves it unknown
            logger.warning("tool_operation_reconcile_error", exc_info=True, extra={"operation_id": row.id})
            return None
        if found is None:
            return None
        sealed = self._seal(found)

        async def applied(r: ToolOperationRepository) -> bool:
            done = await r.settle(row.id, from_statuses=(_S.executing.value, _S.uncertain.value),
                                  status=_S.completed.value, resolution="reconciled", result_sealed=sealed,
                                  tries=row.tries)
            if done:
                await r.add_decision(**_verified_decision(row, "applied", {"result_excerpt": found[:300]}))
            return done

        settled = await self._write(applied, "reconcile_completed", row.id)
        logger.info("tool_operation_reconciled", extra={"operation_id": row.id, "outcome": "completed"})
        return "completed" if settled else None

    # --- the decision --------------------------------------------------------

    async def _assess(self, tool: Tool, arguments: dict, context: ToolContext | None, op: _Operation,
                      row: OperationRow | None, effect: SideEffect, provider: bool):
        """Returns (from_statuses, stale_after) to claim the row with, or
        raises _Stop with the outcome to return without executing."""
        window = tool.execution_timeout + TAKEOVER_GRACE_SECONDS
        reconciled = False
        while True:
            if row is None:
                return None, 0.0
            if row.attempt > self.scope.attempt:
                raise _Stop(OperationOutcome(
                    False, "A newer attempt of this run owns this action; it was not run here.", "superseded", row.id))
            if row.status == _S.completed.value:
                raise _Stop(self._replay(row, op.tool_id))
            if row.status in (_S.pending.value, _S.failed.value):
                return (_S.pending.value, _S.failed.value), 0.0
            if row.status == _S.uncertain.value:
                verdict = None if reconciled else await self._reconcile(tool, arguments, context, row)
                reconciled = True
                if verdict is None:
                    await announce_uncertain(row.id)
                    raise _Stop(self._uncertain(row.id, op.tool_id))
                row = await self._read(op)
                continue
            # executing: maybe still in flight (a concurrent duplicate, or a
            # predecessor that is slow rather than dead) -- wait it out.
            if row.running_for is not None and row.running_for < window:
                await asyncio.sleep(min(_POLL_SECONDS, window - row.running_for))
                row = await self._read(op)
                continue
            if effect == SideEffect.repeatable or provider:
                logger.warning("tool_operation_takeover", extra={"operation_id": row.id, "tool_id": op.tool_id,
                                                                "provider_idempotent": provider})
                return (_S.executing.value,), window
            verdict = await self._reconcile(tool, arguments, context, row)
            reconciled = True
            if verdict is None:
                marked = await self._write(
                    lambda r: r.mark_uncertain(
                        row.id, self.scope.attempt,
                        "The call was interrupted after it started; its outcome is unknown."),
                    "mark_uncertain", row.id)
                if marked is None:
                    raise _Stop(OperationOutcome(
                        False, "This action's state could not be checked; it was not run.", "unavailable", row.id))
            row = await self._read(op)

    async def _claim(self, op: _Operation, row: OperationRow | None, from_statuses, stale_after: float,
                     effect: SideEffect, provider: bool, arguments: dict,
                     context: ToolContext | None = None) -> int | None:
        attempt = self.scope.attempt
        if row is None:
            sealed_args = seal_arguments(arguments, context)
            inserted = await self._write(lambda r: r.insert_pending(
                user_id=self.scope.user_id, workflow_run_id=self.scope.workflow_run_id,
                execution_id=self.scope.execution_id, step_key=self.step_key[:120], tool_id=op.tool_id,
                operation_key=op.key, arguments_digest=op.digest, ordinal=op.ordinal, side_effect=effect.value,
                provider_idempotent=provider, attempt=attempt, summary=_summary(arguments),
                arguments_sealed=sealed_args,
            ), "insert_pending", None)
            if inserted is None:
                raise _Stop(OperationOutcome(False, "This action could not be recorded, so it was not run.",
                                             "unavailable"))
            if not inserted:
                return None  # a concurrent dispatch recorded it first
            row = await self._read(op)
            if row is None:
                return None
            from_statuses = (_S.pending.value,)
        row_id = row.id
        started = await self._write(lambda r: r.start(row_id, attempt, from_statuses=from_statuses,
                                                      stale_after=stale_after), "start", row_id)
        if started is None:
            raise _Stop(OperationOutcome(False, "This action could not be recorded, so it was not run.",
                                         "unavailable", row_id))
        return row_id if started else None

    async def run(
        self,
        tool: Tool,
        arguments: dict[str, Any],
        context: ToolContext | None,
        effect: SideEffect,
        *,
        approve: Callable[[], Awaitable[tuple[dict | None, str]]],
        invoke: Callable[[dict], Awaitable[tuple[bool, str, str]]],
    ) -> OperationOutcome:
        """One recorded call. ``approve()`` runs the executor's approval
        gate and returns (arguments to run with, or None + the denial text);
        ``invoke(args)`` calls the tool and returns (success, output, kind)
        with kind in ok|failed|uncertain|timeout|error."""
        op = self._prepare(tool.id, arguments)
        provider = False
        if effect == SideEffect.external:
            try:
                provider = bool(await tool.provider_idempotency(arguments, context))
            except Exception:  # noqa: BLE001 - unknown means "no"
                provider = False
        approved_args: dict | None = None
        try:
            row = await self._read(op)
            for _ in range(5):  # bounded: each round lost a race to a concurrent dispatch
                from_statuses, stale_after = await self._assess(tool, arguments, context, op, row, effect, provider)
                if approved_args is None:
                    approved_args, denial = await approve()
                    if approved_args is None:
                        return OperationOutcome(False, denial, "not_approved")
                operation_id = await self._claim(op, row, from_statuses, stale_after, effect, provider, arguments,
                                                 context)
                if operation_id is not None:
                    break
                row = await self._read(op)
            else:
                return OperationOutcome(False, "This action is being handled by another worker; it was not run here.",
                                        "busy")
        except _Stop as stop:
            return stop.outcome

        call_args = {**approved_args, "_idempotency_key": op.key} if provider else approved_args
        attempt = self.scope.attempt
        token = _CURRENT.set(_Handle(operation_id, attempt, op.key))
        try:
            success, output, kind = await invoke(call_args)
        except asyncio.CancelledError:
            # Cancelled mid-call (run cancelled, deadline): whether the effect
            # happened is unknown. Recorded as such unless re-sending is safe.
            if effect == SideEffect.external and not provider:
                await asyncio.shield(self._write(lambda r: r.finish(
                    operation_id, attempt, _S.uncertain.value, error="Cancelled while the call was running."),
                    "finish_cancelled", operation_id))
                await asyncio.shield(announce_uncertain(operation_id))
            else:
                await asyncio.shield(self._write(lambda r: r.finish(
                    operation_id, attempt, _S.failed.value, error="Cancelled while the call was running."),
                    "finish_cancelled", operation_id))
            raise
        finally:
            _CURRENT.reset(token)

        if kind == "ok":
            written = await self._write(lambda r: r.finish(
                operation_id, attempt, _S.completed.value, result_sealed=self._seal(output)),
                "finish_completed", operation_id)
            if not written:
                # The effect happened; only its record is missing (or a newer
                # attempt settled the row). The row stays executing/uncertain,
                # so a later dispatch reconciles instead of repeating it.
                logger.error("tool_operation_result_not_persisted",
                             extra={"operation_id": operation_id, "tool_id": tool.id})
            return OperationOutcome(True, output, _S.completed.value, operation_id)
        ambiguous = kind == "uncertain" or (kind in ("timeout", "error") and effect == SideEffect.external)
        if ambiguous and not provider:
            await self._write(lambda r: r.finish(operation_id, attempt, _S.uncertain.value, error=output[:500]),
                              "finish_uncertain", operation_id)
            await announce_uncertain(operation_id)
            return self._uncertain(operation_id, tool.id, output)
        await self._write(lambda r: r.finish(operation_id, attempt, _S.failed.value, error=output[:500]),
                          "finish_failed", operation_id)
        return OperationOutcome(False, output, _S.failed.value, operation_id)

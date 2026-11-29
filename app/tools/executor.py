import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.core.logging import get_logger
from app.core.metrics import TOOL_CALLS, TOOL_DISPATCH, TOOL_DURATION
from app.tools.base import SideEffect, Tool, ToolContext, ToolExecutionError, ToolOutcomeUncertain
from app.tools.registry import ToolRegistry
from app.tools.validation import validate_arguments

logger = get_logger(__name__)

# Upper bound on what one tool call hands back to the model (and stores in
# the idempotency ledger and execution events). Tools bound their own output
# too; this is the executor-wide backstop so no tool -- including a future or
# marketplace one -- can flood the context window or the event log.
MAX_TOOL_OUTPUT_CHARS = 16_000


def bound_output(output: str) -> str:
    if len(output) <= MAX_TOOL_OUTPUT_CHARS:
        return output
    return (
        output[:MAX_TOOL_OUTPUT_CHARS]
        + f"\n[output truncated: {MAX_TOOL_OUTPUT_CHARS} of {len(output)} characters shown]"
    )


# Asks a human whether one tool call may run. Returns (approved, reason).
ApprovalGate = Callable[[Tool, dict], Awaitable[tuple[bool, str]]]


@dataclass
class ToolExecutionResult:
    tool_id: str
    success: bool
    output: str
    # Set only for calls recorded in the idempotency ledger.
    operation_status: str | None = None
    replayed: bool = False


class ToolExecutor:
    """Validates and safely executes a tool call requested by the LLM.

    In order: the tool must exist in the registry; its arguments must
    conform to its schema; a context-bound tool must have a context; a
    tool that requires approval must be approved by a human through the
    approval gate (no gate = denied); then it runs under a bounded
    timeout with every exception caught and normalized. A call whose tool
    declares a side effect, made in a context that carries an idempotency
    ledger (``ToolContext.operations``), is recorded durably first and is
    not executed again once completed (app/tools/idempotency.py). Tool actions are
    observable through structured logs carrying the tool id and outcome
    -- never the raw arguments, which hold user-controlled content.
    """

    def __init__(
        self,
        registry: ToolRegistry,
        context: ToolContext | None = None,
        approval_gate: ApprovalGate | None = None,
    ):
        self._registry = registry
        self._context = context
        self._approval_gate = approval_gate

    def _label(self, tool_id: str) -> str:
        return tool_id if self._registry.get(tool_id) is not None else "unknown"

    def _rejected(self, tool_id: str, outcome: str, output: str) -> ToolExecutionResult:
        TOOL_CALLS.labels(self._label(tool_id), outcome).inc()
        return ToolExecutionResult(tool_id=tool_id, success=False, output=output)

    async def _needs_approval(self, tool: Tool, arguments: dict) -> bool:
        try:
            return await tool.approval_needed(arguments, self._context)
        except Exception:
            logger.error("tool_approval_check_failed", exc_info=True, extra={"tool_id": tool.id})
            return True  # fail closed: when in doubt, ask a human

    async def execute(self, tool_id: str, arguments: dict) -> ToolExecutionResult:
        dispatch_started = time.monotonic()
        tool = self._registry.get(tool_id)
        if tool is None:
            logger.warning("tool_execution_unknown_tool", extra={"tool_id": tool_id})
            return self._rejected(tool_id, "unknown_tool", f"Unknown tool: {tool_id}")

        if not isinstance(arguments, dict):
            logger.warning("tool_execution_invalid_arguments", extra={"tool_id": tool_id})
            return self._rejected(tool_id, "invalid_arguments", "Invalid arguments: expected a JSON object")
        problem = validate_arguments(tool.input_schema, arguments)
        if problem is not None:
            logger.warning("tool_execution_invalid_arguments", extra={"tool_id": tool_id})
            return self._rejected(tool_id, "invalid_arguments", f"Invalid arguments: {problem}")

        if tool.needs_context and self._context is None:
            logger.warning("tool_execution_missing_context", extra={"tool_id": tool_id})
            return self._rejected(tool_id, "missing_context", "This tool is not available here")

        ledger = getattr(self._context, "operations", None)
        effect = SideEffect.none
        if ledger is not None:
            try:
                effect = await tool.side_effect_for(arguments, self._context)
            except Exception:
                logger.error("tool_side_effect_check_failed", exc_info=True, extra={"tool_id": tool_id})
                effect = SideEffect.external  # fail closed: treat as unrepeatable

        TOOL_DISPATCH.labels(tool_id).observe(time.monotonic() - dispatch_started)

        if ledger is None or effect == SideEffect.none:
            approved_args, denial = await self._approve(tool, arguments)
            if approved_args is None:
                return ToolExecutionResult(tool_id=tool_id, success=False, output=denial)
            success, output, _kind = await self._invoke(tool, approved_args)
            return ToolExecutionResult(tool_id=tool_id, success=success, output=output)

        # Side-effecting call inside a run that can be re-dispatched: the
        # durable ledger decides whether it runs, replays a stored result,
        # or is held as uncertain (app/tools/idempotency.py). The approval
        # gate runs only if the call will actually execute.
        outcome = await ledger.run(
            tool, arguments, self._context, effect,
            approve=lambda: self._approve(tool, arguments),
            invoke=lambda args: self._invoke(tool, args),
        )
        if outcome.replayed:
            TOOL_CALLS.labels(tool_id, "replayed").inc()
        return ToolExecutionResult(
            tool_id=tool_id, success=outcome.success, output=bound_output(outcome.output),
            operation_status=outcome.status, replayed=outcome.replayed,
        )

    async def _approve(self, tool: Tool, arguments: dict) -> tuple[dict | None, str]:
        """(arguments to run with, "") or (None, the denial the agent sees)."""
        tool_id = tool.id
        if await self._needs_approval(tool, arguments):
            if self._approval_gate is None:
                logger.warning("tool_execution_approval_unavailable", extra={"tool_id": tool_id})
                return None, (
                    "This tool needs the user's approval, which is not available "
                    "in this context. Continue without it."
                )
            try:
                shown = await tool.approval_summary(arguments, self._context)
            except Exception:  # a summary failure must never skip the gate
                shown = arguments
            approved, reason = await self._approval_gate(tool, shown)
            if not approved:
                logger.info("tool_execution_not_approved", extra={"tool_id": tool_id})
                TOOL_CALLS.labels(tool_id, "not_approved").inc()
                return None, f"The user did not approve this action ({reason}). Continue without it."
            if tool.accepts_approval_flag:
                arguments = {**arguments, "_approved": True}
        return arguments, ""

    async def _invoke(self, tool: Tool, arguments: dict) -> tuple[bool, str, str]:
        """Runs the tool. Returns (success, output, kind); kind is ok, failed
        (the tool reported a definite failure), uncertain (it could not tell
        whether its effect happened), timeout or error (unexpected). The
        output is bounded to MAX_TOOL_OUTPUT_CHARS either way."""
        started = time.monotonic()
        success, output, kind = await self._run(tool, arguments)
        TOOL_CALLS.labels(tool.id, kind).inc()
        TOOL_DURATION.labels(tool.id, kind).observe(time.monotonic() - started)
        return success, bound_output(output), kind

    async def _run(self, tool: Tool, arguments: dict) -> tuple[bool, str, str]:
        tool_id = tool.id
        try:
            call = (
                tool.execute(arguments, self._context)
                if tool.needs_context
                else tool.execute(arguments)
            )
            output = await asyncio.wait_for(call, timeout=tool.execution_timeout)
        except asyncio.TimeoutError:
            logger.warning("tool_execution_timeout", extra={"tool_id": tool_id})
            return False, "Tool execution timed out", "timeout"
        except ToolOutcomeUncertain as exc:
            logger.warning("tool_execution_outcome_uncertain", extra={"tool_id": tool_id})
            return False, str(exc), "uncertain"
        except ToolExecutionError as exc:
            logger.warning("tool_execution_failed", extra={"tool_id": tool_id})
            return False, str(exc), "failed"
        except Exception:
            # A tool implementation raised something other than
            # ToolExecutionError -- a bug in the tool itself. Never
            # let it propagate and crash the agent's response loop.
            logger.error(
                "tool_execution_unexpected_error", exc_info=True, extra={"tool_id": tool_id}
            )
            return False, "Tool execution failed unexpectedly", "error"
        if not isinstance(output, str):
            # The contract is a string result. Anything else (None from a
            # missing return, a dict) is a tool bug: it must not be shown to
            # the model -- or recorded -- as a success.
            logger.error("tool_execution_invalid_result", extra={"tool_id": tool_id})
            return False, "Tool returned an invalid result", "error"
        logger.info("tool_execution_succeeded", extra={"tool_id": tool_id})
        return True, output, "ok"

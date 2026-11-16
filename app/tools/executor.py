import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.core.logging import get_logger
from app.tools.base import Tool, ToolContext, ToolExecutionError
from app.tools.registry import ToolRegistry
from app.tools.validation import validate_arguments

logger = get_logger(__name__)


# Asks a human whether one tool call may run. Returns (approved, reason).
ApprovalGate = Callable[[Tool, dict], Awaitable[tuple[bool, str]]]


@dataclass
class ToolExecutionResult:
    tool_id: str
    success: bool
    output: str


class ToolExecutor:
    """Validates and safely executes a tool call requested by the LLM.

    In order: the tool must exist in the registry; its arguments must
    conform to its schema; a context-bound tool must have a context; a
    tool that requires approval must be approved by a human through the
    approval gate (no gate = denied); then it runs under a bounded
    timeout with every exception caught and normalized. Tool actions are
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

    async def _needs_approval(self, tool: Tool, arguments: dict) -> bool:
        try:
            return await tool.approval_needed(arguments, self._context)
        except Exception:
            logger.error("tool_approval_check_failed", exc_info=True, extra={"tool_id": tool.id})
            return True  # fail closed: when in doubt, ask a human

    async def execute(self, tool_id: str, arguments: dict) -> ToolExecutionResult:
        tool = self._registry.get(tool_id)
        if tool is None:
            logger.warning("tool_execution_unknown_tool", extra={"tool_id": tool_id})
            return ToolExecutionResult(
                tool_id=tool_id, success=False, output=f"Unknown tool: {tool_id}"
            )

        problem = validate_arguments(tool.input_schema, arguments)
        if problem is not None:
            logger.warning("tool_execution_invalid_arguments", extra={"tool_id": tool_id})
            return ToolExecutionResult(
                tool_id=tool_id, success=False, output=f"Invalid arguments: {problem}"
            )

        if tool.needs_context and self._context is None:
            logger.warning("tool_execution_missing_context", extra={"tool_id": tool_id})
            return ToolExecutionResult(
                tool_id=tool_id, success=False, output="This tool is not available here"
            )

        if await self._needs_approval(tool, arguments):
            if self._approval_gate is None:
                logger.warning("tool_execution_approval_unavailable", extra={"tool_id": tool_id})
                return ToolExecutionResult(
                    tool_id=tool_id,
                    success=False,
                    output=(
                        "This tool needs the user's approval, which is not available "
                        "in this context. Continue without it."
                    ),
                )
            try:
                shown = await tool.approval_summary(arguments, self._context)
            except Exception:  # a summary failure must never skip the gate
                shown = arguments
            approved, reason = await self._approval_gate(tool, shown)
            if approved and tool.accepts_approval_flag:
                arguments = {**arguments, "_approved": True}
            if not approved:
                logger.info("tool_execution_not_approved", extra={"tool_id": tool_id})
                return ToolExecutionResult(
                    tool_id=tool_id,
                    success=False,
                    output=f"The user did not approve this action ({reason}). Continue without it.",
                )

        try:
            call = (
                tool.execute(arguments, self._context)
                if tool.needs_context
                else tool.execute(arguments)
            )
            output = await asyncio.wait_for(call, timeout=tool.execution_timeout)
            logger.info("tool_execution_succeeded", extra={"tool_id": tool_id})
            return ToolExecutionResult(tool_id=tool_id, success=True, output=output)
        except asyncio.TimeoutError:
            logger.warning("tool_execution_timeout", extra={"tool_id": tool_id})
            return ToolExecutionResult(
                tool_id=tool_id, success=False, output="Tool execution timed out"
            )
        except ToolExecutionError as exc:
            logger.warning("tool_execution_failed", extra={"tool_id": tool_id})
            return ToolExecutionResult(tool_id=tool_id, success=False, output=str(exc))
        except Exception:
            # A tool implementation raised something other than
            # ToolExecutionError -- a bug in the tool itself. Never
            # let it propagate and crash the agent's response loop.
            logger.error(
                "tool_execution_unexpected_error", exc_info=True, extra={"tool_id": tool_id}
            )
            return ToolExecutionResult(
                tool_id=tool_id, success=False, output="Tool execution failed unexpectedly"
            )

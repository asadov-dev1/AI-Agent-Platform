import asyncio
from dataclasses import dataclass

from app.core.logging import get_logger
from app.tools.base import ToolExecutionError
from app.tools.registry import ToolRegistry

logger = get_logger(__name__)

_TOOL_EXECUTION_TIMEOUT_SECONDS = 5.0


@dataclass
class ToolExecutionResult:
    tool_id: str
    success: bool
    output: str


class ToolExecutor:
    """Validates and safely executes a tool call requested by the LLM.

    Master Spec Sec. 15/26 requirements this satisfies: never allow
    arbitrary tool execution (only registry-known tool ids run), tools
    must have an execution policy (bounded timeout, all exceptions
    caught and normalized), and tool actions must be observable
    (structured logging with tool id and outcome -- never raw
    arguments, which could contain user-controlled content unsafe to
    log verbatim in all cases).
    """

    def __init__(self, registry: ToolRegistry):
        self._registry = registry

    async def execute(self, tool_id: str, arguments: dict) -> ToolExecutionResult:
        tool = self._registry.get(tool_id)
        if tool is None:
            logger.warning("tool_execution_unknown_tool", extra={"tool_id": tool_id})
            return ToolExecutionResult(
                tool_id=tool_id, success=False, output=f"Unknown tool: {tool_id}"
            )

        try:
            output = await asyncio.wait_for(
                tool.execute(arguments), timeout=_TOOL_EXECUTION_TIMEOUT_SECONDS
            )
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

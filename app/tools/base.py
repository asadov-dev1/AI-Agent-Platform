"""Dynamic Tool System (Master Spec Sec. 25-27).

Every tool implements this interface: identity, description, an input
JSON Schema (for the LLM's function-calling request AND for input
validation before execution), a risk level, and an execute() method.

Two real tools are registered (see registry.py): a calculator and a
current-datetime tool. Both are genuinely useful, deterministic, and
safe -- no sandboxing, filesystem, or network access is needed for
either, so no permission/sandbox infrastructure had to be invented to
support them. Tools requiring broader access (file system, code
execution, web search) are NOT implemented here: building them would
require the Sandboxed Execution boundary (Sec. 35) first, which has no
real driver yet either -- adding an unsandboxed "run arbitrary code"
tool would be a genuine security hole, not a demonstration of
extensibility.
"""
from abc import ABC, abstractmethod
from enum import Enum
from typing import Any


class ToolRiskLevel(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"


class ToolExecutionError(Exception):
    """Raised when a tool's execute() fails for any reason.

    Tool implementations should catch their own internal errors and
    re-raise as this type so the executor never needs to know about
    tool-specific exception types.
    """


class Tool(ABC):
    id: str
    description: str
    input_schema: dict[str, Any]  # JSON Schema, also used for OpenAI-style function-calling
    risk_level: ToolRiskLevel

    @abstractmethod
    async def execute(self, arguments: dict[str, Any]) -> str:
        """Runs the tool and returns a string result to feed back to the LLM.

        Must raise ToolExecutionError on failure -- never let an
        unexpected exception escape to the caller.
        """
        raise NotImplementedError

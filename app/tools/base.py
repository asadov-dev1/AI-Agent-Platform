"""Tool system: the contract every tool implements.

A tool declares its identity, a description and JSON Schema for the
model, a risk level, whether a human must approve each call, and whether
it needs the execution's context (who is asking, in which project).

Built-in tools (app/tools/registry.py):

* ``calculator``, ``current_datetime`` -- pure, context-free.
* ``project_file_search``, ``project_file_read`` -- read the extracted
  text of files in the conversation's project (membership-scoped).
* ``memory_search``, ``memory_save`` -- the user's long-term memory.
* ``http_fetch`` -- fetches a public web page. High risk: every call
  needs the user's approval, and the fetch itself is SSRF-hardened.
* ``web_search``, ``web_read`` -- Research Lab: provider-backed web search
  and an approval-free read of one public page (same hardened fetch path).

* ``code_*`` -- AI Coding Environment (app/tools/code_tools.py): search,
  trace, read, edit and run approved sandbox profiles inside ONE coding
  task's isolated git worktree. Only the coding agents are granted them; no
  tool commits, pushes or opens pull requests (that needs the user's approval
  through the API).

There is deliberately no "run arbitrary code" tool here; code execution
exists only as the separate, container-isolated sandbox feature.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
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


@dataclass(frozen=True)
class ToolContext:
    """Who a tool call is running for. Built by the worker from the
    execution's own rows -- never from anything the model produced -- so
    a tool cannot be talked into acting for another user or project."""

    user_id: int
    project_id: int | None = None
    conversation_id: int | None = None
    execution_id: int | None = None
    # Set by goal runs of ``mode == "coding"`` from the run's own config.
    code_task_id: int | None = None
    # The agent the call runs for (set by the worker from the step's own
    # agent definition); scopes agent-specific memory.
    agent_id: str | None = None
    # The task a browser session belongs to ("conv:<id>", "wfrun:<id>"); set
    # by the worker, so a task can only ever reach its own browser session.
    browser_scope: str | None = None


class Tool(ABC):
    id: str
    description: str
    input_schema: dict[str, Any]  # JSON Schema, also used for OpenAI-style function-calling
    risk_level: ToolRiskLevel
    # A human must approve every call (see ToolExecutor's approval gate).
    # Where no gate exists (workflows, evaluations) such a tool is denied.
    requires_approval: bool = False
    # The tool is called as execute(arguments, context) and cannot run
    # without a ToolContext.
    needs_context: bool = False
    # Wall-clock bound on one execute() (the executor default suits quick tools).
    execution_timeout: float = 5.0
    # Dynamic approval: a tool may need a human only for SOME calls (e.g. a
    # browser click that submits a form). When True, the executor passes
    # ``_approved=True`` in the arguments of a call a human approved -- added
    # AFTER schema validation, so a model can never supply it itself.
    accepts_approval_flag: bool = False

    async def approval_needed(self, arguments: dict[str, Any], context: "ToolContext | None") -> bool:
        return self.requires_approval

    async def approval_summary(self, arguments: dict[str, Any], context: "ToolContext | None") -> dict[str, Any]:
        """What the approval request shows the human for this call."""
        return arguments

    @abstractmethod
    async def execute(self, arguments: dict[str, Any], *args: Any) -> str:
        """Runs the tool and returns a string result to feed back to the LLM.

        Context-free tools are called as ``execute(arguments)``; tools
        with ``needs_context`` as ``execute(arguments, context)``.

        Must raise ToolExecutionError on failure -- never let an
        unexpected exception escape to the caller.
        """
        raise NotImplementedError

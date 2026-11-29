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
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ToolRiskLevel(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"


class SideEffect(str, Enum):
    """What executing a tool call again would do (app/tools/idempotency.py).

    * ``none`` -- read-only: never recorded, re-runs freely.
    * ``repeatable`` -- changes state, but running the SAME call again
      leaves the same state (overwrite a file, save a deduplicated memory,
      re-run a confined test). Recorded so a completed call is not re-run;
      an interrupted one is simply run again.
    * ``external`` -- an effect that must not be repeated blindly (an HTTP
      POST, a form submission). An interrupted call becomes ``uncertain``
      unless the provider deduplicates by idempotency key or the tool can
      reconcile it from a recorded reference.
    """

    none = "none"
    repeatable = "repeatable"
    external = "external"


class ToolExecutionError(Exception):
    """Raised when a tool's execute() fails for any reason.

    Tool implementations should catch their own internal errors and
    re-raise as this type so the executor never needs to know about
    tool-specific exception types.
    """


class ToolOutcomeUncertain(ToolExecutionError):
    """The call failed in a way that does not prove the side effect did not
    happen (e.g. the request was sent but no response arrived). The
    idempotency ledger records the operation as ``uncertain`` instead of
    ``failed``, so it is never retried blindly."""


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
    # Durable idempotency ledger of the step / execution this call belongs to
    # (app.tools.idempotency.OperationLedger). None: calls are not recorded
    # (contexts that are never re-run, such as evaluations).
    operations: Any = field(default=None, compare=False, repr=False)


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
    # Idempotency (app/tools/idempotency.py). Default: read-only, unrecorded.
    side_effect: SideEffect = SideEffect.none

    async def side_effect_for(self, arguments: dict[str, Any], context: "ToolContext | None") -> SideEffect:
        """The side-effect class of ONE call (e.g. an HTTP GET is ``none``
        while a POST is ``external``). Must not raise for valid arguments."""
        return self.side_effect

    async def provider_idempotency(self, arguments: dict[str, Any], context: "ToolContext | None") -> bool:
        """True when the system this call reaches deduplicates requests by
        an idempotency key. The executor then passes the operation's stable
        key as ``_idempotency_key`` (added AFTER schema validation, so a
        model cannot supply it) and may safely re-send an interrupted call."""
        return False

    async def reconcile(
        self, arguments: dict[str, Any], context: "ToolContext | None", reference: dict[str, Any] | None
    ) -> str | None:
        """Finds out what an interrupted call actually did, from the
        reference it recorded mid-call (see ``record_operation_reference``)
        or from the target's current state. Returns the call's result when
        the effect is known to have completed; ``None`` when it cannot tell
        (the operation then stays ``uncertain``). Raises ToolExecutionError
        when the effect is known NOT to have happened (it may run again)."""
        return None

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

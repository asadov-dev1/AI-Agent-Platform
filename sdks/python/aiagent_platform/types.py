"""Typed response models. Unknown fields from newer servers are ignored,
so an older SDK keeps working against a newer v1 API."""
from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any, TypeVar

T = TypeVar("T")


def _build(cls: type[T], data: dict[str, Any]) -> T:
    names = {f.name for f in dataclasses.fields(cls)}  # type: ignore[arg-type]
    return cls(**{k: v for k, v in data.items() if k in names})  # type: ignore[call-arg]


@dataclass
class Model:
    @classmethod
    def from_dict(cls: type[T], data: dict[str, Any]) -> T:
        return _build(cls, data)


@dataclass
class Me(Model):
    user_id: int
    username: str
    key_id: int
    key_prefix: str
    name: str
    scopes: list[str]
    rate_limit_per_minute: int
    expires_at: str | None = None
    api_version: str = "v1"


@dataclass
class Conversation(Model):
    id: int
    title: str | None
    project_id: int | None
    created_at: str


@dataclass
class Message(Model):
    id: int
    role: str
    content: str
    status: str  # pending | completed | failed
    created_at: str
    selected_agent_id: str | None = None
    selected_model: str | None = None

    @property
    def done(self) -> bool:
        return self.status in ("completed", "failed")


@dataclass
class Execution(Model):
    id: int
    message_id: int
    conversation_id: int
    status: str
    created_at: str
    selected_agent_id: str | None = None
    selected_model: str | None = None
    started_at: str | None = None
    completed_at: str | None = None


@dataclass
class ExecutionEvent(Model):
    execution_id: int
    sequence: int
    event_type: str
    payload: dict[str, Any]
    created_at: str


@dataclass
class Agent(Model):
    agent_id: str
    display_name: str
    description: str
    capabilities: list[str] = field(default_factory=list)
    source: str = "builtin"


@dataclass
class Workflow(Model):
    id: int
    name: str
    description: str
    definition: dict[str, Any]
    is_enabled: bool
    project_id: int | None = None
    schedule_interval_minutes: int | None = None
    next_run_at: str | None = None
    owner_id: int = 0
    schedule_input: str | None = None
    is_template: bool = False
    trigger_event: str | None = None
    chain_source_id: int | None = None
    chain_on: str | None = None
    has_webhook: bool = False
    created_at: str = ""
    updated_at: str = ""


@dataclass
class WorkflowRun(Model):
    id: int
    status: str
    workflow_id: int | None = None
    goal: str | None = None
    project_id: int | None = None
    budget: dict[str, Any] | None = None
    deadline_at: str | None = None
    decisions: list[Any] = field(default_factory=list)
    config: dict[str, Any] | None = None
    attempt: int = 0
    pause_requested: bool = False
    definition: dict[str, Any] | None = None
    trigger: str = ""
    input: str = ""
    step_results: list[Any] = field(default_factory=list)
    output: str | None = None  # the run's final result once status is "completed"
    error: str | None = None
    total_tokens: int = 0
    cost_usd: str = "0"  # decimal string, as the API returns it
    created_at: str = ""
    started_at: str | None = None
    completed_at: str | None = None
    partial: bool = False  # completed, but some step failed and the run carried on


@dataclass
class Goal(Model):
    id: int
    title: str
    description: str
    importance: int
    status: str
    progress: int
    created_at: str
    run_prompt: str | None = None
    interval_minutes: int | None = None
    deadline_at: str | None = None
    next_run_at: str | None = None
    run_count: int = 0
    milestones: list[Any] = field(default_factory=list)
    last_run_at: str | None = None
    last_run_id: int | None = None
    updated_at: str = ""


@dataclass
class File(Model):
    id: int
    project_id: int
    filename: str
    content_type: str
    size_bytes: int
    status: str
    created_at: str
    has_text: bool = False
    sha256: str = ""
    error: str | None = None
    user_id: int = 0
    processed_at: str | None = None
    chunk_count: int = 0
    embedded_chunks: int = 0


@dataclass
class StreamEvent:
    """One Server-Sent Event. ``id`` is the resume cursor."""

    event: str
    data: dict[str, Any]
    id: str | None = None


# --- tool operations (interactive login: ManagementClient) ---------------------------------
# An operation is one recorded side-effecting tool call. ``uncertain``: the
# platform cannot tell whether it took effect; it is never repeated
# automatically until reconciled or resolved by its owner.


@dataclass
class ToolOperationDecision(Model):
    id: int
    actor: str  # owner | reconciliation
    outcome: str  # applied | not_applied | unresolved
    verified: bool  # True only when the platform checked the external system
    episode: int
    evidence: dict[str, Any]
    note: str | None
    created_at: str


@dataclass
class ToolOperation(Model):
    id: int
    workflow_run_id: int | None
    execution_id: int | None
    step_key: str
    tool_id: str
    status: str  # pending | executing | completed | failed | uncertain
    side_effect: str
    provider_idempotent: bool
    tries: int
    summary: dict[str, Any]
    error: str | None
    resolution: str | None
    resolution_kind: str | None  # verified | owner_confirmed | None
    has_result: bool
    reconcilable: bool
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    uncertain_at: str | None = None
    reference: dict[str, Any] | None = None
    decisions: list[ToolOperationDecision] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ToolOperation":
        operation = _build(cls, {k: v for k, v in data.items() if k != "decisions"})
        operation.decisions = [ToolOperationDecision.from_dict(d) for d in data.get("decisions") or []]
        return operation

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, computed_field, field_validator, model_validator

from app.api.dependencies.params import POSTGRES_INTEGER_MAX

_STEP_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")
_STEP_REF_RE = re.compile(r"^steps\.([a-z][a-z0-9_]{0,31})\.output$")

_EVENT_RE_STR = r"^[a-z][a-z0-9_.:-]{0,63}$"

# Hard ceiling of the schema; the operator's WORKFLOW_MAX_STEPS (<= this)
# is enforced by the service.
MAX_STEPS_HARD_LIMIT = 50


class StepReview(BaseModel):
    """An independent critic checks the step's output against ``criteria``
    (with the step's tool-call record as evidence). A rejection re-runs
    the step with the critic's feedback, at most ``max_revisions`` times;
    a step still rejected after that fails."""

    criteria: str = Field(default="", max_length=1000)
    max_revisions: int = Field(default=1, ge=0, le=3)


_COND_SOURCE_RE = re.compile(r"^(input|output|steps\.[a-z][a-z0-9_]{0,31}\.output)$")


class StepCondition(BaseModel):
    """A safe, declarative predicate (no expression evaluation).

    ``source`` is ``input`` (the run input), ``steps.<id>.output`` (a
    dependency's output) or, inside a loop's ``until``, ``output`` (the
    step's own latest output). Comparisons are case-insensitive."""

    source: str = Field(max_length=64)
    op: Literal["contains", "not_contains", "equals", "not_equals", "is_empty", "not_empty"]
    value: str = Field(default="", max_length=500)

    @field_validator("source")
    @classmethod
    def _valid_source(cls, value: str) -> str:
        if not _COND_SOURCE_RE.fullmatch(value):
            raise ValueError("condition source must be input, output or steps.<id>.output")
        return value


class StepLoop(BaseModel):
    """Re-run the step (feeding back its previous output) until ``until``
    holds on its output, at most ``max_iterations`` times in total."""

    until: StepCondition
    max_iterations: int = Field(default=3, ge=2, le=5)


class StepPosition(BaseModel):
    x: float = Field(ge=-100_000, le=100_000)
    y: float = Field(ge=-100_000, le=100_000)


class WorkflowStep(BaseModel):
    id: str = Field(min_length=1, max_length=32)
    name: str = Field(default="", max_length=120)
    agent_id: str = Field(min_length=1, max_length=64)
    prompt: str = Field(min_length=1, max_length=4000)
    depends_on: list[str] = Field(default_factory=list, max_length=MAX_STEPS_HARD_LIMIT)
    model: str | None = Field(default=None, max_length=128)
    review: StepReview | None = None
    # Branching: the step runs only when ``when`` holds, else it is skipped
    # (and its dependants proceed with an empty output).
    when: StepCondition | None = None
    loop: StepLoop | None = None
    # Error handling: retry a failed step, then either fail the run
    # (default) or carry on with an empty output.
    retries: int = Field(default=0, ge=0, le=3)
    on_error: Literal["fail", "continue"] = "fail"
    # Human checkpoint: the run parks before this step starts and resumes
    # only after the owner approves it (POST /approvals/{id}/approve).
    requires_approval: bool = False
    # Editor canvas position (cosmetic).
    position: StepPosition | None = None

    @field_validator("id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        if not _STEP_ID_RE.fullmatch(value):
            raise ValueError("step id must match ^[a-z][a-z0-9_]{0,31}$")
        return value


class WorkflowDefinition(BaseModel):
    """A DAG of agent steps.

    A step's prompt may contain ``{{input}}`` (the run's input) and
    ``{{steps.<id>.output}}`` for any step it lists in ``depends_on``.
    Steps whose dependencies are all complete run in parallel. The run's
    output is the output of the steps nothing else depends on.
    """

    steps: list[WorkflowStep] = Field(min_length=1, max_length=MAX_STEPS_HARD_LIMIT)

    @model_validator(mode="after")
    def _valid_graph(self) -> "WorkflowDefinition":
        ids = [step.id for step in self.steps]
        if len(set(ids)) != len(ids):
            raise ValueError("step ids must be unique")
        known = set(ids)
        for step in self.steps:
            if len(set(step.depends_on)) != len(step.depends_on):
                raise ValueError(f"step '{step.id}' lists a dependency twice")
            for dependency in step.depends_on:
                if dependency == step.id or dependency not in known:
                    raise ValueError(
                        f"step '{step.id}' depends on unknown step '{dependency}'"
                    )
            for cond in (step.when, step.loop.until if step.loop else None):
                if cond is None:
                    continue
                if cond is step.when and cond.source == "output":
                    raise ValueError(f"step '{step.id}': 'when' cannot test its own output")
                if cond is not step.when and cond.source != "output":
                    raise ValueError(f"step '{step.id}': loop 'until' must test 'output'")
                ref = _STEP_REF_RE.fullmatch(cond.source)
                if ref and ref.group(1) not in step.depends_on:
                    raise ValueError(
                        f"step '{step.id}' tests the output of '{ref.group(1)}' "
                        "without listing it in depends_on"
                    )
            for placeholder in _PLACEHOLDER_RE.findall(step.prompt):
                if placeholder == "input":
                    continue
                match = _STEP_REF_RE.fullmatch(placeholder)
                if match is None:
                    raise ValueError(
                        f"step '{step.id}': unknown placeholder '{{{{{placeholder}}}}}'"
                    )
                if match.group(1) not in step.depends_on:
                    raise ValueError(
                        f"step '{step.id}' uses the output of '{match.group(1)}' "
                        "without listing it in depends_on"
                    )
        problem = dependency_graph_error([step.model_dump() for step in self.steps])
        if problem:
            raise ValueError(problem)
        return self


def dependency_graph_error(steps: list[dict]) -> str | None:
    """Why a step list is not an executable DAG (unknown or self
    dependency, or a cycle), or None. Shared by request validation and the
    executor, which re-checks a stored definition before running it."""
    known = {step.get("id") for step in steps}
    for step in steps:
        for dependency in step.get("depends_on") or []:
            if dependency == step.get("id") or dependency not in known:
                return f"step '{step.get('id')}' depends on unknown step '{dependency}'"
    # Kahn's algorithm: every step must be reachable in dependency order.
    remaining = {step["id"]: set(step.get("depends_on") or []) for step in steps}
    while remaining:
        ready = [step_id for step_id, deps in remaining.items() if not deps]
        if not ready:
            return "step dependencies contain a cycle"
        for step_id in ready:
            del remaining[step_id]
        for deps in remaining.values():
            deps.difference_update(ready)
    return None


class WorkflowCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    definition: WorkflowDefinition
    is_enabled: bool = True
    # Run automatically every N minutes (5 minutes to 30 days); null = manual only.
    schedule_interval_minutes: int | None = Field(default=None, ge=5, le=43_200)
    schedule_input: str | None = Field(default=None, max_length=8000)
    is_template: bool = False
    trigger_event: str | None = Field(default=None, pattern=_EVENT_RE_STR)
    chain_source_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    chain_on: Literal["completed", "failed", "any"] | None = None


class WorkflowUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    definition: WorkflowDefinition | None = None
    is_enabled: bool | None = None
    schedule_interval_minutes: int | None = Field(default=None, ge=5, le=43_200)
    schedule_input: str | None = Field(default=None, max_length=8000)
    is_template: bool | None = None
    trigger_event: str | None = Field(default=None, pattern=_EVENT_RE_STR)
    chain_source_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    chain_on: Literal["completed", "failed", "any"] | None = None
    # Optimistic concurrency (app/core/concurrency.py): the updated_at the client last saw.
    expected_updated_at: datetime | None = None


class WorkflowResponse(BaseModel):
    id: int
    owner_id: int
    project_id: int | None
    name: str
    description: str
    definition: dict
    is_enabled: bool
    schedule_interval_minutes: int | None
    schedule_input: str | None
    next_run_at: datetime | None
    is_template: bool = False
    trigger_event: str | None = None
    chain_source_id: int | None = None
    chain_on: str | None = None
    has_webhook: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}

    @model_validator(mode="before")
    @classmethod
    def _webhook_flag(cls, data):
        # Never expose the secret hash; only whether a webhook exists.
        if not isinstance(data, dict) and hasattr(data, "webhook_secret_hash"):
            return {
                **{k: getattr(data, k) for k in cls.model_fields if k != "has_webhook" and hasattr(data, k)},
                "has_webhook": data.webhook_secret_hash is not None,
            }
        return data


class WebhookSecretResponse(BaseModel):
    """Shown once: the secret is stored only as a hash."""

    url_path: str
    secret: str


class WorkflowEventRequest(BaseModel):
    name: str = Field(pattern=_EVENT_RE_STR)
    input: str = Field(default="", max_length=8000)


class WebhookPayload(BaseModel):
    input: str = Field(default="", max_length=8000)


class WorkflowTemplateItem(BaseModel):
    key: str
    name: str
    description: str
    definition: dict
    builtin: bool
    workflow_id: int | None = None


class WorkflowRunRequest(BaseModel):
    input: str = Field(default="", max_length=8000)


class GoalBudget(BaseModel):
    """Hard limits of an autonomous run. Omitted fields take the
    operator's defaults; none can exceed the operator's ceilings."""

    max_tokens: int | None = Field(default=None, ge=1000, le=5_000_000)
    max_duration_seconds: int | None = Field(default=None, ge=30, le=86_400)
    max_revisions: int | None = Field(default=None, ge=0, le=3)
    max_cost_usd: float | None = Field(default=None, gt=0, le=10_000)


class GoalRunRequest(BaseModel):
    goal: str = Field(min_length=8, max_length=4000)
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    budget: GoalBudget = Field(default_factory=GoalBudget)
    # None = operator default (GOAL_REQUIRE_PLAN_APPROVAL).
    require_plan_approval: bool | None = None
    # A model for the independent critic (must be an allowed model).
    critic_model: str | None = Field(default=None, max_length=128)
    # Evidence-based completion check of the final output against the
    # goal's requirements. None = the platform default (on).
    verify_output: bool | None = None


class RunRetryRequest(BaseModel):
    """Optional fresh allowance for a run that stopped on its budget."""

    budget: GoalBudget | None = None


class PlanEditRequest(BaseModel):
    """The user's edited plan. Same DAG contract as a stored workflow;
    steps may be added, removed, reordered, re-delegated or re-worded."""

    definition: WorkflowDefinition


class PlanDecisionRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class WorkflowRunResponse(BaseModel):
    id: int
    workflow_id: int | None
    goal: str | None = None
    project_id: int | None = None
    budget: dict | None = None
    deadline_at: datetime | None = None
    decisions: list = []
    config: dict | None = None
    attempt: int = 0
    pause_requested: bool = False
    definition: dict | None = None
    status: str
    trigger: str
    input: str
    step_results: list
    output: str | None
    error: str | None
    total_tokens: int
    cost_usd: str
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None

    model_config = {"from_attributes": True}

    @computed_field
    @property
    def partial(self) -> bool:
        """Completed, but at least one step failed and the run carried on
        (``on_error: continue``): the output covers only part of the plan."""
        return self.status == "completed" and any(
            isinstance(s, dict) and s.get("status") == "failed" for s in self.step_results
        )

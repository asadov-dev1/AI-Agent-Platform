import re
from datetime import datetime

from pydantic import BaseModel, Field, field_validator, model_validator

from app.api.dependencies.params import POSTGRES_INTEGER_MAX

_STEP_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")
_STEP_REF_RE = re.compile(r"^steps\.([a-z][a-z0-9_]{0,31})\.output$")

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


class WorkflowStep(BaseModel):
    id: str = Field(min_length=1, max_length=32)
    name: str = Field(default="", max_length=120)
    agent_id: str = Field(min_length=1, max_length=64)
    prompt: str = Field(min_length=1, max_length=4000)
    depends_on: list[str] = Field(default_factory=list, max_length=MAX_STEPS_HARD_LIMIT)
    model: str | None = Field(default=None, max_length=128)
    review: StepReview | None = None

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
        # Kahn's algorithm: every step must be reachable in dependency order.
        remaining = {step.id: set(step.depends_on) for step in self.steps}
        while remaining:
            ready = [step_id for step_id, deps in remaining.items() if not deps]
            if not ready:
                raise ValueError("step dependencies contain a cycle")
            for step_id in ready:
                del remaining[step_id]
            for deps in remaining.values():
                deps.difference_update(ready)
        return self


class WorkflowCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    definition: WorkflowDefinition
    is_enabled: bool = True
    # Run automatically every N minutes (5 minutes to 30 days); null = manual only.
    schedule_interval_minutes: int | None = Field(default=None, ge=5, le=43_200)
    schedule_input: str | None = Field(default=None, max_length=8000)


class WorkflowUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    definition: WorkflowDefinition | None = None
    is_enabled: bool | None = None
    schedule_interval_minutes: int | None = Field(default=None, ge=5, le=43_200)
    schedule_input: str | None = Field(default=None, max_length=8000)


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
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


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

"""Request/response models for the autonomy control surface (Phase 16)."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.schemas.memory import MemoryResponse


class CrossProjectSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    # The project the knowledge will be used in (excluded from the sources).
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    # Source projects to draw from; each must be accessible to the caller.
    project_ids: list[int] | None = Field(default=None, max_length=12)
    scope: Literal["workspace", "all"] = "workspace"
    limit: int = Field(default=5, ge=1, le=10)
    min_relevance: float = Field(default=0.3, ge=0, le=1)


class ProvenanceSource(BaseModel):
    source_type: str
    source_id: int | None
    source_ref: str | None


class CrossProjectHitResponse(BaseModel):
    memory: MemoryResponse
    relevance: float
    project_id: int
    project_name: str
    workspace_id: int
    sources: list[ProvenanceSource]


# --- autonomous projects ---------------------------------------------------

_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,31}$"


class MilestoneSpec(BaseModel):
    id: str = Field(pattern=_ID_PATTERN)
    title: str = Field(min_length=1, max_length=120)
    goal: str = Field(min_length=8, max_length=2000)
    depends_on: list[str] = Field(default_factory=list, max_length=12)
    # Consequential milestone: the owner must approve before it starts.
    requires_approval: bool = False


class ProjectBudget(BaseModel):
    max_tokens: int | None = Field(default=None, ge=1000, le=50_000_000)
    max_cost_usd: float | None = Field(default=None, gt=0, le=100_000)


class AutonomousProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    objective: str = Field(min_length=8, max_length=2000)
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    milestones: list[MilestoneSpec] = Field(min_length=1, max_length=50)
    budget: ProjectBudget = Field(default_factory=ProjectBudget)
    require_plan_approval: bool | None = None
    verify_output: bool | None = None
    critic_model: str | None = Field(default=None, max_length=128)


class AutonomousProjectUpdate(BaseModel):
    """Only a paused project's budget can be raised or lowered."""
    budget: ProjectBudget


class MilestoneResponse(BaseModel):
    id: str
    title: str
    goal: str
    depends_on: list[str]
    requires_approval: bool
    status: str
    run_id: int | None = None
    run_status: str | None = None
    attempts: int = 0
    summary: str | None = None
    error: str | None = None
    tokens: int = 0
    cost_usd: str = "0.000000"
    started_at: str | None = None
    completed_at: str | None = None


class CheckpointResponse(BaseModel):
    at: str
    kind: str
    milestone: str | None = None
    run_id: int | None = None
    note: str = ""
    tokens: int | None = None


class AutonomousProjectResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int | None
    title: str
    objective: str
    status: str
    budget: dict | None
    config: dict | None
    total_tokens: int
    cost_usd: str
    error: str | None
    milestones: list[MilestoneResponse]
    progress: float
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None


class AutonomousProjectDetail(AutonomousProjectResponse):
    checkpoints: list[CheckpointResponse]


# --- performance and proactive insights ----------------------------------------


class PerformanceBucket(BaseModel):
    steps: int
    completion_rate: float | None
    review_pass_rate: float | None
    revision_rate: float | None
    reliability: float | None
    avg_latency_ms: int | None
    avg_tokens: int | None


class PerformanceSummary(BaseModel):
    window_days: int
    runs: int
    run_completion_rate: float | None
    verification_first_pass_rate: float | None
    avg_cost_usd: str | None
    total_tokens: int
    avg_duration_seconds: float | None
    model_fallbacks: int
    failure_causes: dict[str, int]
    agents: dict[str, PerformanceBucket]
    models: dict[str, PerformanceBucket]


class InsightAction(BaseModel):
    kind: str
    label: str


class Insight(BaseModel):
    kind: Literal["blocker", "missing_requirement", "risk", "next_action"]
    severity: Literal["critical", "warning", "info"]
    title: str
    detail: str
    resource_type: str
    resource_id: int | None
    action: InsightAction | None = None

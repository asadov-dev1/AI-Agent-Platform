from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.schemas.workflows import GoalBudget

Depth = Literal["quick", "standard", "deep"]


class ResearchCreateRequest(BaseModel):
    question: str = Field(min_length=8, max_length=2000)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    project_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    depth: Depth = "standard"
    budget: GoalBudget = Field(default_factory=GoalBudget)
    # None = operator default (GOAL_REQUIRE_PLAN_APPROVAL).
    require_plan_approval: bool | None = None
    critic_model: str | None = Field(default=None, max_length=128)


class ResearchUpdateRequest(BaseModel):
    """Start an update of a finished research: same question unless a new
    one is given; the earlier source library is carried over."""

    question: str | None = Field(default=None, min_length=8, max_length=2000)
    depth: Depth | None = None
    budget: GoalBudget = Field(default_factory=GoalBudget)
    require_plan_approval: bool | None = None
    critic_model: str | None = Field(default=None, max_length=128)


class ResearchRenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ResearchSummary(BaseModel):
    id: int
    title: str
    question: str
    project_id: int | None
    parent_id: int | None
    run_id: int | None
    depth: str
    # The goal run's status (queued | running | planned | paused |
    # completed | failed | cancelled); "unknown" if the run is gone.
    status: str
    report_status: str
    source_count: int
    total_tokens: int
    cost_usd: str
    created_at: datetime
    updated_at: datetime
    report_generated_at: datetime | None


class ResearchRunInfo(BaseModel):
    """The execution side, for progress display; controls (approve/edit
    plan, pause, resume, retry, cancel) are the /workflow-runs endpoints."""

    status: str
    error: str | None
    definition: dict | None
    step_results: list
    decisions: list
    config: dict | None
    budget: dict | None
    deadline_at: datetime | None
    attempt: int
    pause_requested: bool
    started_at: datetime | None
    completed_at: datetime | None


class ResearchDetail(ResearchSummary):
    subquestions: list
    report: dict | None
    # The report as ordered blocks ({kind: title|h1|h2|p|li, text}) with
    # inline [n] citations -- the same model the exports render.
    document: list[dict] | None
    report_error: str | None
    run: ResearchRunInfo | None


class SourceResponse(BaseModel):
    id: int
    research_id: int
    url: str
    title: str
    domain: str
    published_at: datetime | None
    snippet: str
    fetched: bool
    carried_from_id: int | None
    provenance: list
    retrieved_at: datetime

    model_config = {"from_attributes": True}


class SourceDetail(SourceResponse):
    content: str | None


class ClaimResponse(BaseModel):
    id: int
    research_id: int
    claim_text: str
    kind: str
    status: str
    time_sensitive: bool
    section: str
    supporting: list
    contradicting: list
    independent_domains: int
    note: str
    challenge: str | None
    created_at: datetime

    model_config = {"from_attributes": True}

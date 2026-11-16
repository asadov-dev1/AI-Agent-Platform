from datetime import datetime

from pydantic import BaseModel, Field, model_validator

MAX_CASES_HARD_LIMIT = 100


class EvaluationCase(BaseModel):
    """One test: an input, and how the answer is judged.

    Deterministic checks: every ``expected_contains`` string must appear
    in the answer and no ``forbidden_contains`` string may (both
    case-insensitive). ``rubric`` additionally asks an LLM judge for a
    0-1 score against the stated criteria. At least one of the three is
    required -- a case that judges nothing cannot be scored.
    """

    name: str = Field(min_length=1, max_length=120)
    input: str = Field(min_length=1, max_length=4000)
    expected_contains: list[str] = Field(default_factory=list, max_length=10)
    forbidden_contains: list[str] = Field(default_factory=list, max_length=10)
    rubric: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _judges_something(self) -> "EvaluationCase":
        for values in (self.expected_contains, self.forbidden_contains):
            if any(not v.strip() or len(v) > 200 for v in values):
                raise ValueError("check strings must be 1-200 non-blank characters")
        if not (self.expected_contains or self.forbidden_contains or (self.rubric or "").strip()):
            raise ValueError(
                "a case needs expected_contains, forbidden_contains or a rubric"
            )
        return self


class SuiteCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=1000)
    cases: list[EvaluationCase] = Field(min_length=1, max_length=MAX_CASES_HARD_LIMIT)


class SuiteUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    cases: list[EvaluationCase] | None = Field(
        default=None, min_length=1, max_length=MAX_CASES_HARD_LIMIT
    )


class SuiteResponse(BaseModel):
    id: int
    name: str
    description: str
    cases: list
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class EvaluationRunRequest(BaseModel):
    agent_id: str = Field(min_length=1, max_length=64)
    # Omitted = the platform's default model for medium-complexity tasks.
    model: str | None = Field(default=None, max_length=128)


class EvaluationRunResponse(BaseModel):
    id: int
    suite_id: int
    agent_id: str
    model: str
    status: str
    results: list
    score: float | None
    passed_cases: int
    total_cases: int
    total_tokens: int
    cost_usd: str
    avg_latency_ms: int | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None

    model_config = {"from_attributes": True}


class LeaderboardEntry(BaseModel):
    """Best completed run of one agent/model pair on a suite."""

    rank: int
    agent_id: str
    model: str
    run_id: int
    score: float
    passed_cases: int
    total_cases: int
    avg_latency_ms: int | None
    total_tokens: int
    cost_usd: str
    completed_at: datetime | None

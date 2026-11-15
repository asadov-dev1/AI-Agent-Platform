from datetime import datetime

from pydantic import BaseModel, Field

from app.domain.conversations.task_analysis_model import (
    ComplexityLevel,
    RiskLevel,
    TaskCategory,
)


class TaskAnalysisResult(BaseModel):
    """What the LLM must return, strictly validated before persistence."""

    task_category: TaskCategory
    complexity: ComplexityLevel
    required_agents: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    estimated_risk_level: RiskLevel
    suggested_execution_steps: list[str] = Field(default_factory=list)


class TaskAnalysisResponse(TaskAnalysisResult):
    """What the API returns -- includes persistence identity."""

    id: int
    message_id: int
    created_at: datetime

    model_config = {"from_attributes": True}

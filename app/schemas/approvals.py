from datetime import datetime

from pydantic import BaseModel, Field


class ApprovalResponse(BaseModel):
    id: int
    execution_id: int | None
    workflow_run_id: int | None = None
    tool_id: str
    risk_level: str
    arguments: dict
    status: str
    reason: str | None
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None

    model_config = {"from_attributes": True}


class ApprovalDecisionRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)

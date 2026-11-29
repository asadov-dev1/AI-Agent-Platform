from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ToolOperationResponse(BaseModel):
    """One recorded side-effecting tool call. The stored result is never
    returned here (it is sealed and only replayed to the run that made it);
    ``summary`` is a redacted view of the arguments."""

    id: int
    workflow_run_id: int | None
    execution_id: int | None
    step_key: str
    tool_id: str
    status: str
    side_effect: str
    provider_idempotent: bool
    tries: int
    summary: dict
    error: str | None
    resolution: str | None
    has_result: bool
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class ToolOperationResolveRequest(BaseModel):
    # completed: the action DID take effect (a re-run replays this instead of
    # repeating it). not_executed: it did NOT (a re-run may perform it).
    outcome: Literal["completed", "not_executed"]
    note: str | None = Field(default=None, max_length=500)

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# How a settled operation's outcome was established:
# verified        -- the platform checked the external system (tool reconciliation);
# owner_confirmed -- the owner asserted it; the platform did not verify it.
ResolutionKind = Literal["verified", "owner_confirmed"]


class ToolOperationResponse(BaseModel):
    """One recorded side-effecting tool call. The stored result is never
    returned here (it is sealed and only replayed to the run that made it);
    ``summary`` is a redacted view of the original arguments."""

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
    # For an uncertain operation: why its outcome is unknown.
    error: str | None
    resolution: str | None
    resolution_kind: ResolutionKind | None
    has_result: bool
    # True when this tool can check the external system for the outcome
    # (POST .../reconcile) and the original call can still be inspected.
    reconcilable: bool
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    uncertain_at: datetime | None


class ToolOperationDecisionResponse(BaseModel):
    id: int
    # owner: an assertion by the owner. reconciliation: the platform's check.
    actor: Literal["owner", "reconciliation"]
    outcome: Literal["applied", "not_applied", "unresolved"]
    # True only when the platform established the outcome itself.
    verified: bool
    episode: int
    evidence: dict
    note: str | None
    created_at: datetime


class ToolOperationDetailResponse(ToolOperationResponse):
    # Non-secret handle on the external effect the tool recorded mid-call
    # (e.g. a browser action id or a provider request id).
    reference: dict | None
    decisions: list[ToolOperationDecisionResponse]


class ToolOperationResolveRequest(BaseModel):
    """The owner's decision about an uncertain operation.

    confirmed_applied: the action DID take effect (a re-run replays this
    instead of repeating it). confirmed_not_applied: it did NOT (a re-run
    may perform it). unresolved: the owner looked and cannot tell yet --
    recorded, the operation stays uncertain and is still never repeated.
    ``completed`` / ``not_executed`` are accepted aliases of the first two.
    """

    outcome: Literal["confirmed_applied", "confirmed_not_applied", "unresolved", "completed", "not_executed"]
    note: str | None = Field(default=None, max_length=500)

    @property
    def canonical(self) -> str:
        return {"completed": "confirmed_applied", "not_executed": "confirmed_not_applied"}.get(
            self.outcome, self.outcome)

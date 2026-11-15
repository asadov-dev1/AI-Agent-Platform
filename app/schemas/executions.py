from datetime import datetime
from typing import Any

from pydantic import BaseModel


class ExecutionResponse(BaseModel):
    """One agent execution. An execution belongs to exactly one assistant
    message and shares its id (``message_id`` is spelled out so clients
    do not have to know that)."""

    id: int
    message_id: int
    conversation_id: int
    # pending | running | completed | failed
    status: str
    selected_agent_id: str | None = None
    selected_model: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None


class ExecutionEventResponse(BaseModel):
    """One entry of an execution's ordered event log. ``sequence`` is
    strictly increasing within an execution and is the resume cursor for
    both this API (``after_sequence``) and the SSE stream."""

    execution_id: int
    sequence: int
    event_type: str
    payload: dict[str, Any]
    created_at: datetime

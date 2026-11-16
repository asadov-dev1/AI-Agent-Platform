"""Request/response models for the browser-extension API (Phase 17)."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.dependencies.params import POSTGRES_INTEGER_MAX

Browser = Literal["chrome", "firefox"]
ExtensionAction = Literal["summarize", "explain", "ask", "research", "save_memory", "send_project"]
IdInt = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)


class PairingStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    browser: Browser
    device_name: str = Field(min_length=1, max_length=80)
    extension_version: str | None = Field(default=None, max_length=32)


class PairingStarted(BaseModel):
    device_code: str
    user_code: str
    verification_path: str
    expires_in: int
    interval: int


class PairingPoll(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_code: str = Field(min_length=20, max_length=128)


class PairingStatus(BaseModel):
    status: Literal["pending", "approved", "denied", "expired"]
    interval: int | None = None
    key: str | None = None
    connection_id: int | None = None
    expires_at: datetime | None = None
    permissions: dict | None = None


class PairingInfo(BaseModel):
    browser: str
    device_name: str
    extension_version: str | None
    expires_at: datetime
    requested_from_ip: str | None


class PairingDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool
    actions: list[ExtensionAction] | None = Field(default=None, max_length=6)
    page_content: bool = False


class ConnectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actions: list[ExtensionAction] | None = Field(default=None, max_length=6)
    page_content: bool | None = None
    domain_rules: dict[str, Literal["allow", "block"]] | None = None


class ConnectionResponse(BaseModel):
    id: int
    browser: str
    device_name: str
    extension_version: str | None
    permissions: dict
    domain_rules: dict
    status: Literal["active", "revoked", "key_expired"]
    action_count: int
    last_used_at: datetime | None
    created_at: datetime
    revoked_at: datetime | None
    key_expires_at: datetime | None = None


class ActivityEntry(BaseModel):
    id: int
    action: str
    outcome: str
    details: dict
    created_at: datetime

    model_config = {"from_attributes": True}


class PageContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=500)
    selected_text: str | None = Field(default=None, max_length=40_000)
    page_content: str | None = Field(default=None, max_length=120_000)


class Consent(BaseModel):
    """What the user explicitly approved in the extension for THIS action."""
    model_config = ConfigDict(extra="forbid")
    selection: bool = False
    page_content: bool = False


class ExtensionActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: ExtensionAction
    url: str = Field(min_length=8, max_length=2000)
    context: PageContext
    consent: Consent
    instruction: str | None = Field(default=None, max_length=1000)
    conversation_id: int | None = IdInt
    project_id: int | None = IdInt
    autonomous_project_id: int | None = IdInt
    agent_id: str | None = Field(default=None, max_length=64)

    @field_validator("url")
    @classmethod
    def _no_whitespace(cls, v: str) -> str:
        if any(c.isspace() for c in v):
            raise ValueError("invalid url")
        return v


class ExtensionActionResult(BaseModel):
    action: str
    conversation_id: int | None = None
    message_id: int | None = None
    research_id: int | None = None
    memory_id: int | None = None
    project_id: int | None = None
    redactions: dict[str, int]
    truncated: bool


class ProjectRef(BaseModel):
    id: int
    name: str


class ExtensionStatus(BaseModel):
    connected: bool
    connection_id: int
    browser: str
    permissions: dict
    domain_rules: dict
    projects: list[ProjectRef]
    key_expires_at: datetime | None


class TaskItem(BaseModel):
    kind: Literal["research", "autonomous_project"]
    id: int
    title: str
    status: str
    progress: float | None = None
    updated_at: datetime


class TaskFeed(BaseModel):
    items: list[TaskItem]
    pending_approvals: int

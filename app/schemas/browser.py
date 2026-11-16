from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class BrowserStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["navigate", "click", "fill", "select", "press", "scroll", "wait", "extract"]
    url: str | None = Field(default=None, max_length=2000)
    ref: str | None = Field(default=None, max_length=20)
    text: str | None = Field(default=None, max_length=2000)
    key: str | None = Field(default=None, max_length=20)
    direction: Literal["up", "down"] | None = None
    ms: int | None = Field(default=None, ge=0, le=5000)
    selector: str | None = Field(default=None, max_length=200)
    submit: bool | None = None


class BrowserSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: int = Field(ge=1)
    name: str = Field(default="Browser session", min_length=1, max_length=120)
    allowed_domains: list[str] = Field(default_factory=list, max_length=20)


class BrowserActionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[BrowserStep] = Field(min_length=1, max_length=20)
    # The user's explicit confirmation of sensitive steps (submissions,
    # purchases, account changes, outgoing messages).
    confirmed: bool = False


class BrowserSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    status: str
    scope_key: str | None
    current_url: str | None
    title: str | None
    allowed_domains: list[str]
    action_count: int
    expires_at: datetime
    created_at: datetime
    closed_at: datetime | None


class BrowserActionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    session_id: int
    sandbox_id: int | None
    approval_id: int | None
    requested_by: str
    status: str
    steps: list[dict]
    sensitive_category: str | None
    results: list[dict]
    violations: list[str]
    error_code: str | None
    error: str | None
    url: str | None
    title: str | None
    has_screenshot: bool = False
    created_at: datetime
    completed_at: datetime | None


class BrowserActionDetail(BrowserActionResponse):
    page_text: str | None = None
    elements: list[dict] = Field(default_factory=list)


class BrowserStatusResponse(BaseModel):
    enabled: bool
    allowed_domains: list[str]
    max_steps: int

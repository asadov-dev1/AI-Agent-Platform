import re
from datetime import datetime
from typing import Literal
from zoneinfo import available_timezones

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.api.dependencies.params import POSTGRES_INTEGER_MAX

Severity = Literal["info", "warning", "critical"]
_EVENT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class MonitorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min_change_ratio: float = Field(default=0.01, ge=0, le=1)
    ignore_patterns: list[str] = Field(default_factory=list, max_length=10)
    keywords: list[str] = Field(default_factory=list, max_length=10)
    absent_keywords: list[str] = Field(default_factory=list, max_length=10)
    keyword_severity: Severity = "warning"
    number_pattern: str | None = Field(default=None, max_length=200)
    number_below: float | None = None
    number_above: float | None = None
    json_path: str | None = Field(default=None, max_length=200)  # api: dotted path to watch
    expect_status_ok: bool = True
    failure_threshold: int = Field(default=3, ge=1, le=20)
    recency: Literal["any", "week", "month", "year"] = "week"  # research

    @field_validator("ignore_patterns", "keywords", "absent_keywords")
    @classmethod
    def _bounded(cls, v: list[str]) -> list[str]:
        if any(len(i) > 200 or not i for i in v):
            raise ValueError("entries must be 1-200 characters")
        return v

    @field_validator("ignore_patterns", "number_pattern")
    @classmethod
    def _regex_ok(cls, v):
        for p in ([v] if isinstance(v, str) else (v or [])):
            try:
                re.compile(p)
            except re.error as exc:
                raise ValueError(f"invalid regular expression: {exc}") from exc
        return v


class MonitorCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["web", "api", "research"]
    target: str = Field(min_length=3, max_length=2000)
    interval_minutes: int = Field(default=60, ge=5, le=60 * 24 * 30)
    config: MonitorConfig = Field(default_factory=MonitorConfig)
    trigger_event: str | None = Field(default=None, max_length=64)
    goal_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)

    @field_validator("trigger_event")
    @classmethod
    def _event(cls, v):
        if v is not None and not _EVENT_RE.match(v):
            raise ValueError("trigger_event must be a lowercase slug")
        return v

    @model_validator(mode="after")
    def _target(self):
        if self.kind in ("web", "api") and not self.target.startswith("https://"):
            raise ValueError("web and api monitors need an https:// URL")
        return self


class MonitorUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    interval_minutes: int | None = Field(default=None, ge=5, le=60 * 24 * 30)
    config: MonitorConfig | None = None
    trigger_event: str | None = Field(default=None, max_length=64)
    goal_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)

    @field_validator("trigger_event")
    @classmethod
    def _event(cls, v):
        if v is not None and not _EVENT_RE.match(v):
            raise ValueError("trigger_event must be a lowercase slug")
        return v


class MonitorResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    kind: str
    target: str
    config: dict
    interval_minutes: int
    status: str
    trigger_event: str | None
    goal_id: int | None
    next_run_at: datetime | None
    last_checked_at: datetime | None
    last_changed_at: datetime | None
    consecutive_failures: int
    check_count: int
    sources: dict
    created_at: datetime


class MonitorCheckResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    monitor_id: int
    ok: bool
    changed: bool
    triggered: bool
    severity: str
    change_ratio: float | None
    summary: str
    error: str | None
    notified: bool
    duration_ms: int
    created_at: datetime


class Milestone(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    done: bool = False


class GoalCreate(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(default="", max_length=4000)
    run_prompt: str | None = Field(default=None, min_length=8, max_length=4000)
    importance: int = Field(default=3, ge=1, le=5)
    deadline_at: datetime | None = None
    interval_minutes: int | None = Field(default=None, ge=15, le=60 * 24 * 90)
    milestones: list[Milestone] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def _recurring_needs_prompt(self):
        if self.interval_minutes is not None and not self.run_prompt:
            raise ValueError("a recurring goal needs a run_prompt")
        return self


class GoalUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    run_prompt: str | None = Field(default=None, min_length=8, max_length=4000)
    importance: int | None = Field(default=None, ge=1, le=5)
    deadline_at: datetime | None = None
    interval_minutes: int | None = Field(default=None, ge=15, le=60 * 24 * 90)
    milestones: list[Milestone] | None = Field(default=None, max_length=30)
    progress: int | None = Field(default=None, ge=0, le=100)
    note: str | None = Field(default=None, max_length=1000)
    # Optimistic concurrency (app/core/concurrency.py): the updated_at the client last saw.
    expected_updated_at: datetime | None = None


class GoalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    description: str
    run_prompt: str | None
    importance: int
    deadline_at: datetime | None
    status: str
    progress: int
    milestones: list
    interval_minutes: int | None
    next_run_at: datetime | None
    last_run_at: datetime | None
    last_run_id: int | None
    run_count: int
    created_at: datetime
    updated_at: datetime


class GoalEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    goal_id: int
    kind: str
    progress: int | None
    note: str
    run_id: int | None
    created_at: datetime


class PriorityItem(BaseModel):
    goal: GoalResponse
    score: float
    reasons: list[str]


class PreferencesPayload(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    in_app_enabled: bool = True
    min_severity: Severity = "info"
    muted_kinds: list[str] = Field(default_factory=list, max_length=20)
    timezone: str = "UTC"
    quiet_enabled: bool = False
    quiet_start_minute: int = Field(default=1320, ge=0, le=1439)
    quiet_end_minute: int = Field(default=420, ge=0, le=1439)
    critical_bypass_quiet: bool = True
    max_per_hour: int = Field(default=20, ge=1, le=500)
    email_enabled: bool = False
    email_min_severity: Severity = "warning"

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v):
        if v not in available_timezones():
            raise ValueError("unknown IANA timezone")
        return v


class PreferencesResponse(PreferencesPayload):
    # Read-only: the address is set and verified through its own endpoints.
    email_address: str | None = None
    email_verified: bool = False
    email_available: bool = False  # SMTP configured on this deployment


class EmailAddressRequest(BaseModel):
    address: str = Field(min_length=3, max_length=254)

    @field_validator("address")
    @classmethod
    def _addr(cls, v):
        v = v.strip()
        local, at, domain = v.rpartition("@")
        if not at or not local or "." not in domain or any(c.isspace() or c in "<>,;\"\\" for c in v):
            raise ValueError("invalid email address")
        return v


class EmailVerifyRequest(BaseModel):
    code: str = Field(pattern=r"^[0-9]{6}$")

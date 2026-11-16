from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.code.runner import PROFILES
from app.schemas.workflows import GoalBudget

Id = Field(ge=1, le=POSTGRES_INTEGER_MAX)
TaskKind = Literal["change", "bugfix", "refactor", "optimize", "document", "explain"]


class ConnectRequest(BaseModel):
    host: str = Field(min_length=3, max_length=255)
    token: str = Field(min_length=8, max_length=500)


class ConnectionResponse(BaseModel):
    id: int
    provider: str
    host: str
    account_login: str
    token_hint: str
    created_at: datetime
    last_used_at: datetime | None
    model_config = {"from_attributes": True}


class RepositoryResponse(BaseModel):
    path: str
    clone_url: str
    default_branch: str
    private: bool
    can_push: bool


class CodeProjectCreate(BaseModel):
    project_id: int = Id
    repo_url: str = Field(min_length=10, max_length=400)
    connection_id: int | None = Field(default=None, ge=1, le=POSTGRES_INTEGER_MAX)
    branch: str | None = Field(default=None, min_length=1, max_length=120)
    name: str | None = Field(default=None, min_length=1, max_length=200)


class CodeProjectResponse(BaseModel):
    id: int
    project_id: int
    connection_id: int | None
    name: str
    host: str
    repo_path: str
    default_branch: str
    can_push: bool
    status: str
    error: str | None
    base_commit: str | None
    index_status: str
    index_error: str | None
    indexed_commit: str | None
    indexed_at: datetime | None
    file_count: int
    symbol_count: int
    chunk_count: int
    embedded_chunks: int
    architecture: dict | None
    created_at: datetime
    model_config = {"from_attributes": True}


class TreeEntry(BaseModel):
    name: str
    path: str
    type: Literal["dir", "file"]
    size: int | None


class FileContent(BaseModel):
    path: str
    content: str
    size: int
    language: str | None


class FileWrite(BaseModel):
    content: str = Field(max_length=2_000_000)


class SearchHitResponse(BaseModel):
    path: str
    start_line: int
    end_line: int
    snippet: str
    match: Literal["semantic", "text"]
    score: float | None


class SymbolResponse(BaseModel):
    name: str
    qualname: str
    kind: str
    path: str
    line: int
    end_line: int
    signature: str
    doc: str


class ReferenceResponse(BaseModel):
    path: str
    line: int
    container: str


class TraceResponse(BaseModel):
    name: str
    definitions: list[SymbolResponse]
    callers: list[ReferenceResponse]
    callees: list[str]
    approximate: bool = True


class DependencyResponse(BaseModel):
    path: str
    imports: list[dict]
    imported_by: list[str]
    symbols: list[SymbolResponse]


class TaskCreate(BaseModel):
    code_project_id: int = Id
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=8, max_length=6000)
    kind: TaskKind = "change"
    # False: create the branch/worktree only and edit by hand.
    start_agents: bool = True
    budget: GoalBudget = Field(default_factory=GoalBudget)
    require_plan_approval: bool | None = None
    critic_model: str | None = Field(default=None, max_length=128)


class TaskResponse(BaseModel):
    id: int
    code_project_id: int
    run_id: int | None
    title: str
    description: str
    branch: str
    base_commit: str
    head_commit: str | None = None
    status: str
    run_status: str | None = None
    error: str | None
    summary: str | None
    review_verdict: str | None
    approved_commit: str | None
    approved_at: datetime | None
    approved_acknowledged: list
    pull_request: dict | None
    dirty: bool = False
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


class ChangedFile(BaseModel):
    status: str
    path: str
    sensitive: bool = False


class DiffResponse(BaseModel):
    base_commit: str
    head_commit: str
    dirty: bool
    diff: str
    truncated: bool
    files: list[ChangedFile]
    additions: int
    deletions: int
    diff_sha256: str


class CommitRequest(BaseModel):
    message: str = Field(min_length=3, max_length=2000)
    acknowledge_findings: bool = False


class CommitResponse(BaseModel):
    commit: str
    review_verdict: str


class RollbackRequest(BaseModel):
    mode: Literal["uncommitted", "to_commit"]
    commit: str | None = Field(default=None, min_length=40, max_length=40)


class RunRequest(BaseModel):
    profile: Literal[PROFILES]  # type: ignore[valid-type]
    params: dict = Field(default_factory=dict)
    timeout_seconds: int | None = Field(default=None, ge=1, le=300)


class CommandResponse(BaseModel):
    id: int
    task_id: int
    sandbox_id: int | None
    profile: str
    description: str
    requested_by: str
    status: str | None = None
    exit_code: int | None = None
    stdout: str | None = None
    stderr: str | None = None
    created_at: datetime


class ReviewRequest(BaseModel):
    use_model: bool = True
    include_tests: bool = False
    check_upstream: bool = False


class FindingResponse(BaseModel):
    severity: str
    category: str
    rule: str
    message: str
    path: str | None = None
    line: int | None = None
    source: str = "static"


class ReviewResponse(BaseModel):
    id: int
    task_id: int
    verdict: str
    summary: str
    findings: list[FindingResponse]
    tests: dict | None
    reviewer_model: str | None
    reviewer_note: str | None
    head_commit: str
    diff_sha256: str
    created_at: datetime
    model_config = {"from_attributes": True}


class ApproveRequest(BaseModel):
    commit: str = Field(min_length=40, max_length=40)
    acknowledge_sensitive: bool = False
    accept_blocked: bool = False


class PullRequestEdit(BaseModel):
    title: str = Field(min_length=3, max_length=250)
    body: str = Field(max_length=20_000)


class PublishRequest(BaseModel):
    commit: str = Field(min_length=40, max_length=40)
    draft: bool = True

"""AI Coding Environment: git connections, code projects, code
intelligence, coding tasks (worktrees), diff/commit/rollback, sandbox runs,
review, approval and publishing.

Execution by agents is a goal run; follow, approve the plan, pause, resume
or cancel it with the /api/v1/workflow-runs/{run_id}/... endpoints (the task
exposes its ``run_id``). Everything is owner-scoped: another user's ids
answer 404, exactly like missing ones.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import POSTGRES_INTEGER_MAX, BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import NotFoundError
from app.database.session import get_db_session
from app.domain.code.models import CodeCommand
from app.domain.sandbox.models import Sandbox
from app.domain.users.models import User
from app.repositories.code_repository import CodeRepository
from app.schemas.code import (
    ApproveRequest, CodeProjectCreate, CodeProjectResponse, CommandResponse, CommitRequest, CommitResponse,
    ConnectionResponse, ConnectRequest, DependencyResponse, DiffResponse, FileContent, FileWrite, PublishRequest,
    PullRequestEdit, ReferenceResponse, RepositoryResponse, ReviewRequest, ReviewResponse, RollbackRequest,
    RunRequest, SearchHitResponse, SymbolResponse, TaskCreate, TaskResponse, TraceResponse, TreeEntry,
)
from app.services.code_connection_service import CodeConnectionService
from app.services.code_exec_service import CodeExecService
from app.services.code_intel_service import CodeIntelService
from app.services.code_project_service import CodeProjectService
from app.services.code_publish_service import CodePublishService
from app.services.code_review_service import CodeReviewService
from app.services.code_task_service import CodeTaskService

router = APIRouter(prefix="/api/v1/code", tags=["code"])
_settings = get_settings()

IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
PathQuery = Annotated[str, Query(min_length=1, max_length=400)]
DirQuery = Annotated[str, Query(max_length=400)]
TextQuery = Annotated[str, Query(min_length=2, max_length=300)]
NameQuery = Annotated[str, Query(min_length=1, max_length=200)]


def _symbol(symbol, path: str) -> SymbolResponse:
    return SymbolResponse(
        name=symbol.name, qualname=symbol.qualname, kind=symbol.kind, path=path, line=symbol.line,
        end_line=symbol.end_line, signature=symbol.signature, doc=symbol.doc,
    )


# --- connections ---------------------------------------------------------------------------
@router.post("/connections", response_model=ConnectionResponse, status_code=status.HTTP_201_CREATED)
async def connect_account(
    payload: ConnectRequest, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("code_connect", 10)),
) -> ConnectionResponse:
    connection = await CodeConnectionService(session).connect(current_user.id, payload.host, payload.token, request)
    response = ConnectionResponse.model_validate(connection)
    await session.commit()
    return response


@router.get("/connections", response_model=list[ConnectionResponse])
async def list_connections(
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)
) -> list[ConnectionResponse]:
    return [ConnectionResponse.model_validate(c) for c in await CodeConnectionService(session).list(current_user.id)]


@router.delete("/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connection(
    connection_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> Response:
    await CodeConnectionService(session).delete(connection_id, current_user.id, request)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/connections/{connection_id}/repositories", response_model=list[RepositoryResponse])
async def list_repositories(
    connection_id: IdPath,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("code_repos", 20)),
) -> list[RepositoryResponse]:
    repos = await CodeConnectionService(session).repositories(connection_id, current_user.id)
    await session.commit()
    return [RepositoryResponse(path=r.path, clone_url=r.clone_url, default_branch=r.default_branch,
                               private=r.private, can_push=r.can_push) for r in repos]


# --- projects ---------------------------------------------------------------------------------
@router.post("/projects", response_model=CodeProjectResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_project(
    payload: CodeProjectCreate, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("code_project_create", _settings.rate_limit_workflow_run_per_minute)),
) -> CodeProjectResponse:
    project = await CodeProjectService(session).create(current_user.id, payload, request)
    response = CodeProjectResponse.model_validate(project)
    await session.commit()
    return response


@router.get("/projects", response_model=list[CodeProjectResponse])
async def list_projects(
    before_id: BeforeIdQuery = None, limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[CodeProjectResponse]:
    rows = await CodeRepository(session).list_projects(current_user.id, before_id, limit)
    return [CodeProjectResponse.model_validate(r) for r in rows]


@router.get("/projects/{code_project_id}", response_model=CodeProjectResponse)
async def get_project(
    code_project_id: IdPath,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> CodeProjectResponse:
    return CodeProjectResponse.model_validate(await CodeProjectService(session).get(code_project_id, current_user.id))


@router.delete("/projects/{code_project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    code_project_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> Response:
    service = CodeProjectService(session)
    directory = await service.delete(code_project_id, current_user.id, request)
    await session.commit()
    await service.remove_workspace(directory)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/projects/{code_project_id}/reindex", response_model=CodeProjectResponse, status_code=status.HTTP_202_ACCEPTED)
async def reindex_project(
    code_project_id: IdPath,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("code_reindex", 6)),
) -> CodeProjectResponse:
    project = await CodeProjectService(session).reindex(code_project_id, current_user.id)
    response = CodeProjectResponse.model_validate(project)
    await session.commit()
    return response


@router.post("/projects/{code_project_id}/sync", response_model=CodeProjectResponse, status_code=status.HTTP_202_ACCEPTED)
async def sync_project(
    code_project_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("code_sync", 6)),
) -> CodeProjectResponse:
    project = await CodeProjectService(session).sync(code_project_id, current_user.id, request)
    response = CodeProjectResponse.model_validate(project)
    await session.commit()
    return response


# --- repository browsing & intelligence (main checkout / index) -------------------------------
@router.get("/projects/{code_project_id}/tree", response_model=list[TreeEntry])
async def project_tree(
    code_project_id: IdPath, path: DirQuery = "",
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[TreeEntry]:
    project = await CodeProjectService(session).get(code_project_id, current_user.id)
    files = CodeTaskService(session).files
    return [TreeEntry(**e) for e in await files.list_dir(files.repo_path(project), path.strip("/"))]


@router.get("/projects/{code_project_id}/file", response_model=FileContent)
async def project_file(
    code_project_id: IdPath, path: PathQuery,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> FileContent:
    project = await CodeProjectService(session).get(code_project_id, current_user.id)
    files = CodeTaskService(session).files
    text, size = await files.read(files.repo_path(project), path)
    return FileContent(path=path, content=text, size=size, language=files.language(path))


@router.get("/projects/{code_project_id}/search", response_model=list[SearchHitResponse])
async def search_code(
    code_project_id: IdPath, q: TextQuery, limit: int = Query(default=10, ge=1, le=30),
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("code_search", 60)),
) -> list[SearchHitResponse]:
    project = await CodeProjectService(session).get(code_project_id, current_user.id)
    hits = await CodeIntelService(session).search(project, q, limit)
    return [SearchHitResponse(path=h.path, start_line=h.start_line, end_line=h.end_line, snippet=h.snippet,
                              match=h.match, score=h.score) for h in hits]  # type: ignore[arg-type]


@router.get("/projects/{code_project_id}/symbols", response_model=list[SymbolResponse])
async def find_symbols(
    code_project_id: IdPath, name: NameQuery, kind: Annotated[str | None, Query(pattern="^(class|function|method)$")] = None,
    limit: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[SymbolResponse]:
    project = await CodeProjectService(session).get(code_project_id, current_user.id)
    return [_symbol(s, p) for s, p in await CodeIntelService(session).symbols(project, name, kind, limit)]


@router.get("/projects/{code_project_id}/trace", response_model=TraceResponse)
async def trace_symbol(
    code_project_id: IdPath, name: NameQuery,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> TraceResponse:
    project = await CodeProjectService(session).get(code_project_id, current_user.id)
    result = await CodeIntelService(session).trace(project, name)
    return TraceResponse(
        name=result["name"], definitions=[_symbol(s, p) for s, p in result["definitions"]],
        callers=[ReferenceResponse(path=p, line=e.line, container=e.container) for e, p in result["callers"]],
        callees=result["callees"],
    )


@router.get("/projects/{code_project_id}/dependencies", response_model=DependencyResponse)
async def file_dependencies(
    code_project_id: IdPath, path: PathQuery,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> DependencyResponse:
    project = await CodeProjectService(session).get(code_project_id, current_user.id)
    result = await CodeIntelService(session).dependencies(project, path)
    return DependencyResponse(
        path=result["path"], imports=result["imports"], imported_by=result["imported_by"],
        symbols=[_symbol(s, p) for s, p in result["symbols"]],
    )


# --- tasks ---------------------------------------------------------------------------------------
async def _task_response(service: CodeTaskService, task, project) -> TaskResponse:
    return TaskResponse(**await service.detail(task, project))


@router.post("/tasks", response_model=TaskResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_task(
    payload: TaskCreate, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("code_task_create", _settings.rate_limit_workflow_run_per_minute)),
) -> TaskResponse:
    service = CodeTaskService(session)
    task = await service.create(current_user.id, payload, request)
    project = await CodeRepository(session).get_project(task.code_project_id, current_user.id)
    response = await _task_response(service, task, project)
    await session.commit()
    return response


@router.get("/tasks", response_model=list[TaskResponse])
async def list_tasks(
    code_project_id: Annotated[int | None, Query(ge=1, le=POSTGRES_INTEGER_MAX)] = None,
    before_id: BeforeIdQuery = None, limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[TaskResponse]:
    rows = await CodeRepository(session).list_tasks(current_user.id, code_project_id, before_id, limit)
    service = CodeTaskService(session)
    out = []
    for task in rows:  # list view: no per-row git calls
        data = {c.name: getattr(task, c.name) for c in task.__table__.columns}
        out.append(TaskResponse(**data, run_status=await service.run_status(task)))
    return out


@router.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task(
    task_id: IdPath,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    return await _task_response(service, task, project)


@router.get("/tasks/{task_id}/tree", response_model=list[TreeEntry])
async def task_tree(
    task_id: IdPath, path: DirQuery = "",
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[TreeEntry]:
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    return [TreeEntry(**e) for e in await service.files.list_dir(service.files.task_path(project, task), path.strip("/"))]


@router.get("/tasks/{task_id}/file", response_model=FileContent)
async def task_file(
    task_id: IdPath, path: PathQuery,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> FileContent:
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    text, size = await service.files.read(service.files.task_path(project, task), path)
    return FileContent(path=path, content=text, size=size, language=service.files.language(path))


@router.put("/tasks/{task_id}/file", response_model=FileContent)
async def write_task_file(
    task_id: IdPath, path: PathQuery, payload: FileWrite, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("code_file_write", 120)),
) -> FileContent:
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    await service._require_idle(task)
    size = await service.files.write(project, task, path, payload.content)
    await session.commit()
    return FileContent(path=path, content=payload.content, size=size, language=service.files.language(path))


@router.delete("/tasks/{task_id}/file", status_code=status.HTTP_204_NO_CONTENT)
async def delete_task_file(
    task_id: IdPath, path: PathQuery,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> Response:
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    await service._require_idle(task)
    await service.files.delete(project, task, path)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/tasks/{task_id}/diff", response_model=DiffResponse)
async def task_diff(
    task_id: IdPath,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> DiffResponse:
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    return DiffResponse(**await service.diff(task, project))


@router.post("/tasks/{task_id}/commit", response_model=CommitResponse)
async def commit_task(
    task_id: IdPath, payload: CommitRequest, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> CommitResponse:
    commit, verdict = await CodeTaskService(session).commit(task_id, current_user.id, payload, request)
    await session.commit()
    return CommitResponse(commit=commit, review_verdict=verdict)


@router.post("/tasks/{task_id}/rollback", response_model=TaskResponse)
async def rollback_task(
    task_id: IdPath, payload: RollbackRequest, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    service = CodeTaskService(session)
    await service.rollback(task_id, current_user.id, payload, request)
    task, project = await service.get(task_id, current_user.id)
    response = await _task_response(service, task, project)
    await session.commit()
    return response


@router.post("/tasks/{task_id}/discard", response_model=TaskResponse)
async def discard_task(
    task_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    service = CodeTaskService(session)
    task = await service.discard(task_id, current_user.id, request)
    response = TaskResponse(**{c.name: getattr(task, c.name) for c in task.__table__.columns})
    await session.commit()
    return response


# --- sandbox runs ---------------------------------------------------------------------------------
async def _command_response(session: AsyncSession, command: CodeCommand) -> CommandResponse:
    sandbox = await session.get(Sandbox, command.sandbox_id) if command.sandbox_id else None
    return CommandResponse(
        id=command.id, task_id=command.task_id, sandbox_id=command.sandbox_id, profile=command.profile,
        description=command.description, requested_by=command.requested_by, created_at=command.created_at,
        status=sandbox.status if sandbox else None, exit_code=sandbox.exit_code if sandbox else None,
        stdout=sandbox.stdout if sandbox else None, stderr=sandbox.stderr if sandbox else None,
    )


@router.post("/tasks/{task_id}/run", response_model=CommandResponse, status_code=status.HTTP_202_ACCEPTED)
async def run_command(
    task_id: IdPath, payload: RunRequest,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("code_run", _settings.rate_limit_sandbox_create_per_minute)),
) -> CommandResponse:
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    executor = CodeExecService(session, _settings, service.files.task_path)
    command, _ = await executor.submit(task, project, payload.profile, payload.params, "user", payload.timeout_seconds)
    response = await _command_response(session, command)
    await session.commit()
    return response


@router.get("/tasks/{task_id}/commands", response_model=list[CommandResponse])
async def list_commands(
    task_id: IdPath,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[CommandResponse]:
    task, _ = await CodeTaskService(session).get(task_id, current_user.id)
    rows = await CodeRepository(session).list_commands(task.id)
    return [await _command_response(session, c) for c in rows]


# --- review / approval / publishing ---------------------------------------------------------------
@router.post("/tasks/{task_id}/review", response_model=ReviewResponse)
async def review_task(
    task_id: IdPath, payload: ReviewRequest,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("code_review", 10)),
) -> ReviewResponse:
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    review, _ = await CodeReviewService(session).review(
        task, project, use_model=payload.use_model, include_tests=payload.include_tests,
        check_upstream=payload.check_upstream, actor_user_id=current_user.id,
    )
    response = ReviewResponse.model_validate(review)
    await session.commit()
    return response


@router.get("/tasks/{task_id}/reviews", response_model=list[ReviewResponse])
async def list_reviews(
    task_id: IdPath,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> list[ReviewResponse]:
    task, _ = await CodeTaskService(session).get(task_id, current_user.id)
    return [ReviewResponse.model_validate(r) for r in await CodeRepository(session).list_reviews(task.id)]


@router.post("/tasks/{task_id}/approve", response_model=TaskResponse)
async def approve_task(
    task_id: IdPath, payload: ApproveRequest, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    await CodePublishService(session).approve(task_id, current_user.id, payload, request)
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    response = await _task_response(service, task, project)
    await session.commit()
    return response


@router.post("/tasks/{task_id}/approval/revoke", response_model=TaskResponse)
async def revoke_approval(
    task_id: IdPath, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    await CodePublishService(session).revoke(task_id, current_user.id, request)
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    response = await _task_response(service, task, project)
    await session.commit()
    return response


@router.post("/tasks/{task_id}/pull-request", response_model=TaskResponse)
async def prepare_pull_request(
    task_id: IdPath,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    await CodePublishService(session).prepare_pull_request(task_id, current_user.id)
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    response = await _task_response(service, task, project)
    await session.commit()
    return response


@router.put("/tasks/{task_id}/pull-request", response_model=TaskResponse)
async def edit_pull_request(
    task_id: IdPath, payload: PullRequestEdit,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
) -> TaskResponse:
    await CodePublishService(session).edit_pull_request(task_id, current_user.id, payload.title, payload.body)
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    response = await _task_response(service, task, project)
    await session.commit()
    return response


@router.post("/tasks/{task_id}/publish", response_model=TaskResponse)
async def publish_task(
    task_id: IdPath, payload: PublishRequest, request: Request,
    current_user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session),
    _rate: None = Depends(rate_limiter("code_publish", 6)),
) -> TaskResponse:
    await CodePublishService(session).publish(task_id, current_user.id, payload, request)
    service = CodeTaskService(session)
    task, project = await service.get(task_id, current_user.id)
    response = await _task_response(service, task, project)
    await session.commit()
    return response

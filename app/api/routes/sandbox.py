from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.params import BeforeIdQuery
from app.api.dependencies.rate_limit import rate_limiter
from app.core.config import get_settings
from app.core.exceptions import NotFoundError, ValidationAppError
from app.database.session import get_db_session
from app.domain.sandbox.models import SandboxRuntime, SandboxStatus
from app.domain.users.models import User
from app.services.usage_meter_service import UsageMeterService
from app.repositories.sandbox_repository import SandboxEventRepository, SandboxRepository
from app.repositories.workspace_repository import ProjectRepository
from app.schemas.sandbox import (
    SandboxCreateRequest,
    SandboxEventResponse,
    SandboxResponse,
    SandboxTerminateRequest,
)

router = APIRouter(prefix="/api/v1/sandbox", tags=["sandbox"])
_settings = get_settings()


def _sandbox_service(session: AsyncSession) -> SandboxRepository:
    return SandboxRepository(session)


def _sandbox_event_service(session: AsyncSession) -> SandboxEventRepository:
    return SandboxEventRepository(session)


def _project_service(session: AsyncSession) -> ProjectRepository:
    return ProjectRepository(session)


@router.post("", response_model=SandboxResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_sandbox(
    payload: SandboxCreateRequest,
    project_id: int = Query(..., ge=1, description="Project ID"),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    _rate_limit: None = Depends(
        rate_limiter("sandbox_create", _settings.rate_limit_sandbox_create_per_minute)
    ),
) -> SandboxResponse:
    # Verify user has access to the project
    project = await _project_service(session).get_accessible(project_id, current_user.id)
    if project is None:
        raise NotFoundError("Project not found")

    # Plan limit on monthly sandbox execution time (no-op without a plan limit).
    await UsageMeterService(session).ensure_available(current_user.id, "sandbox_seconds")
    await UsageMeterService(session).ensure_project_org_available(project_id, "sandbox_seconds")

    # Validate runtime (the request schema already constrains this; the enum
    # check keeps the route correct for programmatic callers).
    try:
        SandboxRuntime(payload.runtime)
    except ValueError:
        raise ValidationAppError(f"Unsupported runtime: {payload.runtime}")

    # Validate files structure and size
    total_size = (
        sum(len(v.encode("utf-8")) for v in payload.files.values())
        if payload.files
        else 0
    )
    if total_size > payload.max_output_bytes:
        raise ValidationAppError("Total file size exceeds max_output_bytes limit")

    # A sandbox may only reference a conversation the caller owns; otherwise
    # a forged id could associate executions with another tenant's thread.
    if payload.conversation_id is not None:
        from app.repositories.conversation_repository import ConversationRepository

        conversation = await ConversationRepository(session).get_owned(
            payload.conversation_id, current_user.id
        )
        if conversation is None:
            raise NotFoundError("Conversation not found")

    # Validate file paths (also enforced by the request schema; kept here as
    # defence in depth against future callers constructing the model
    # programmatically rather than through JSON validation).
    for path in payload.files.keys():
        if path.startswith("/") or ".." in path or "\x00" in path:
            raise ValidationAppError(f"Invalid file path: {path}")

    sandbox = await _sandbox_service(session).create(
        project_id=project_id,
        user_id=current_user.id,
        runtime=payload.runtime,
        command=payload.command,
        files=payload.files,
        environment=payload.environment,
        conversation_id=payload.conversation_id,
        cpu_limit=payload.cpu_limit,
        memory_limit_mb=payload.memory_limit_mb,
        timeout_seconds=payload.timeout_seconds,
        max_output_bytes=payload.max_output_bytes,
    )

    # Create initial sandbox_queued event
    from app.repositories.sandbox_repository import SandboxEventRepository
    event_repo = SandboxEventRepository(session)
    await event_repo.add(
        sandbox_id=sandbox.id,
        sequence=1,
        event_type="sandbox_queued",
        payload={
            "sandbox_id": sandbox.id,
            "project_id": project_id,
            "runtime": payload.runtime,
        },
    )

    # Create outbox entry for sandbox dispatch
    from app.repositories.outbox_repository import OutboxRepository
    outbox_repo = OutboxRepository(session)
    await outbox_repo.add(
        task_type="sandbox",
        sandbox_id=sandbox.id,
        payload={
            "sandbox_id": sandbox.id,
        },
    )

    # The outbox row committed above is the single dispatch path. The
    # Celery Beat outbox poller publishes it after this transaction
    # commits; no direct send_task here (that would create a second,
    # non-durable dispatch path and a duplicate-execution race).
    await session.commit()

    return SandboxResponse.model_validate(sandbox)


@router.get("", response_model=list[SandboxResponse])
async def list_sandboxes(
    project_id: int | None = Query(default=None, ge=1),
    before_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[SandboxResponse]:
    if project_id is not None:
        # Verify access to project
        project = await _project_service(session).get_accessible(project_id, current_user.id)
        if project is None:
            raise NotFoundError("Project not found")
        sandboxes = await SandboxRepository(session).list_for_project(
            project_id, current_user.id, before_id, limit
        )
    else:
        sandboxes = await SandboxRepository(session).list_for_user(
            current_user.id, before_id, limit
        )

    return [SandboxResponse.model_validate(s) for s in sandboxes]


@router.get("/{sandbox_id}", response_model=SandboxResponse)
async def get_sandbox(
    sandbox_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SandboxResponse:
    sandbox = await SandboxRepository(session).get_by_user_and_id(sandbox_id, current_user.id)
    if sandbox is None:
        raise NotFoundError("Sandbox not found")
    return SandboxResponse.model_validate(sandbox)


@router.get("/{sandbox_id}/events", response_model=list[SandboxEventResponse])
async def get_sandbox_events(
    sandbox_id: int,
    after_sequence: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[SandboxEventResponse]:
    sandbox = await SandboxRepository(session).get_by_user_and_id(sandbox_id, current_user.id)
    if sandbox is None:
        raise NotFoundError("Sandbox not found")

    events = await SandboxEventRepository(session).get_events_after_sequence(
        sandbox_id, after_sequence, limit
    )
    return [SandboxEventResponse.model_validate(e) for e in events]


@router.post("/{sandbox_id}/terminate", response_model=SandboxResponse)
async def terminate_sandbox(
    sandbox_id: int,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> SandboxResponse:
    sandbox = await SandboxRepository(session).get_by_user_and_id(sandbox_id, current_user.id)
    if sandbox is None:
        raise NotFoundError("Sandbox not found")

    # The guarded UPDATE is the decision point, not the read above: it only
    # matches a row that is still queued/starting/running, and it takes the
    # row lock that every worker and reaper transition also takes. So the
    # termination either wins outright or loses to a transition that
    # already committed; it can never be overwritten afterwards. The
    # sandbox worker that owns the container observes the new status and
    # kills and removes the container and its workspace.
    repo = SandboxRepository(session)
    completed_at = datetime.now(timezone.utc)
    terminated = await repo.terminate_sandbox(sandbox_id, completed_at)

    if terminated:
        event_repo = SandboxEventRepository(session)
        await event_repo.add_idempotent(
            sandbox_id=sandbox_id,
            sequence=await event_repo.get_max_sequence(sandbox_id) + 1,
            event_type="sandbox_terminated",
            payload={
                "sandbox_id": sandbox_id,
                "terminated_at": completed_at.isoformat(),
            },
        )

    # Refresh sandbox before commit to avoid MissingGreenlet error
    await session.refresh(sandbox)
    if not terminated and sandbox.status != SandboxStatus.terminated.value:
        # Finished on its own (completed/failed/timed_out) first.
        raise ValidationAppError(f"Cannot terminate sandbox in status: {sandbox.status}")
    # A repeated termination is idempotent: same row, no second event.
    response = SandboxResponse.model_validate(sandbox)
    await session.commit()
    return response

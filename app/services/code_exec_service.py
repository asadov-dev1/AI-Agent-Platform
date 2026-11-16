"""Runs approved profiles for a coding task in the existing sandbox.

The task's worktree is snapshotted into a normal sandbox run (offline
container, read-only source mount, non-root, AppArmor/seccomp-confined),
so every limit, timeout, termination and cleanup path of the sandbox
applies unchanged. Nothing here executes code on the API/worker host.
"""
import asyncio
import time

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.code.runner import RunProfileError, build_run_spec
from app.code.workspace import WorkspaceError, snapshot_for_sandbox
from app.core.config import Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.database.session import new_worker_session_context
from app.domain.code.models import CodeCommand, CodeProject, CodeTask
from app.domain.sandbox.models import Sandbox, SandboxStatus
from app.repositories.code_repository import CodeRepository
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.sandbox_repository import SandboxEventRepository, SandboxRepository
from app.repositories.workspace_repository import ProjectMemberRepository

_MAX_CONCURRENT_PER_USER = 3
_TERMINAL = {s.value for s in SandboxStatus if s.value not in ("queued", "starting", "running")}
_OUTPUT_CAP = 256 * 1024
_RESULT_CHARS = 6000


class CodeExecService:
    def __init__(self, session: AsyncSession, settings: Settings, worktree):
        self._session = session
        self._settings = settings
        self._worktree = worktree  # callable (project, task) -> Path

    async def submit(
        self, task: CodeTask, project: CodeProject, profile: str, params: dict, requested_by: str,
        timeout_seconds: int | None = None,
    ) -> tuple[CodeCommand, Sandbox]:
        if task.status not in ("draft", "running", "ready"):
            raise ConflictError("This task is closed")
        if await ProjectMemberRepository(self._session).get(project.project_id, task.owner_id) is None:
            raise NotFoundError("Project not found")
        from app.services.usage_meter_service import UsageMeterService

        await UsageMeterService(self._session).ensure_available(task.owner_id, "sandbox_seconds")
        await UsageMeterService(self._session).ensure_project_org_available(project.project_id, "sandbox_seconds")
        try:
            spec = build_run_spec(profile, params)
        except RunProfileError as exc:
            raise ValidationAppError(str(exc)) from exc
        running = (await self._session.execute(
            select(func.count()).select_from(CodeCommand).join(Sandbox, Sandbox.id == CodeCommand.sandbox_id)
            .where(CodeCommand.owner_id == task.owner_id,
                   Sandbox.status.in_([SandboxStatus.queued.value, SandboxStatus.starting.value, SandboxStatus.running.value]))
        )).scalar_one()
        if running >= _MAX_CONCURRENT_PER_USER:
            raise ConflictError("Too many commands are already running; wait for one to finish")
        directory = self._worktree(project, task)
        try:
            files = await asyncio.to_thread(
                snapshot_for_sandbox, directory, self._settings.code_sandbox_snapshot_files,
                self._settings.code_sandbox_snapshot_bytes,
            )
        except (WorkspaceError, FileNotFoundError, OSError) as exc:
            raise ConflictError(str(exc) or "The task workspace is not available") from exc
        sandbox = await SandboxRepository(self._session).create(
            project_id=project.project_id, user_id=task.owner_id, runtime=spec.runtime, command=spec.command,
            files=files, environment={}, timeout_seconds=timeout_seconds or self._settings.code_run_timeout_seconds,
            max_output_bytes=_OUTPUT_CAP,
        )
        await SandboxEventRepository(self._session).add(
            sandbox_id=sandbox.id, sequence=1, event_type="sandbox_queued",
            payload={"sandbox_id": sandbox.id, "project_id": project.project_id, "runtime": spec.runtime},
        )
        await OutboxRepository(self._session).add(task_type="sandbox", sandbox_id=sandbox.id, payload={"sandbox_id": sandbox.id})
        command = await CodeRepository(self._session).add_command(
            owner_id=task.owner_id, task_id=task.id, sandbox_id=sandbox.id, profile=profile,
            description=spec.description[:300], requested_by=requested_by,
        )
        return command, sandbox


async def wait_for_sandbox(sandbox_id: int, timeout: float, poll: float = 1.0) -> Sandbox | None:
    """Polls the durable sandbox row (fresh session each time) until it is
    terminal or ``timeout`` passes (returns the row as last seen)."""
    deadline = time.monotonic() + timeout
    last = None
    while True:
        async with new_worker_session_context() as session:
            last = await SandboxRepository(session).get_fresh(sandbox_id)
        if last is None or last.status in _TERMINAL or time.monotonic() >= deadline:
            return last
        await asyncio.sleep(poll)


def format_result(sandbox: Sandbox | None, description: str) -> str:
    if sandbox is None:
        return f"{description}: the sandbox run disappeared."
    if sandbox.status not in _TERMINAL:
        return f"{description}: still {sandbox.status} (sandbox run #{sandbox.id}); not finished within the wait limit."
    out = (sandbox.stdout or "")[-_RESULT_CHARS:]
    err = (sandbox.stderr or "")[-_RESULT_CHARS:]
    return (
        f"{description}: {sandbox.status}, exit code {sandbox.exit_code}\n"
        f"--- stdout ---\n{out or '(empty)'}\n--- stderr ---\n{err or '(empty)'}"
    )

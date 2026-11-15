"""Real-PostgreSQL regression tests: a sandbox that exceeds its execution
deadline is persisted as ``timed_out`` (not ``failed``) with a
``sandbox_timed_out`` event.

The worker's own ``new_worker_session_context`` is used, exactly like the
Celery task. Docker is never invoked: the container process is a fake that
never finishes, so the launcher's real timeout path runs. Each test creates
and deletes only its own user (cascading to workspace/project/sandbox rows).
"""
import asyncio
from datetime import datetime
from uuid import uuid4

from sqlalchemy import delete

from app.core.config import get_settings
from app.database.session import new_worker_session_context
from app.domain.sandbox.models import Sandbox
from app.domain.users.models import User
from app.repositories.sandbox_repository import (
    SandboxEventRepository,
    SandboxRepository,
)
from app.repositories.user_repository import UserRepository
from app.repositories.workspace_repository import (
    ProjectRepository,
    WorkspaceRepository,
)
from app.workers import tasks as tasks_module


class _HangingProcess:
    """A docker CLI stand-in that runs until it is killed."""

    def __init__(self, on_kill=None):
        self.returncode = None
        self.killed = False
        self._on_kill = on_kill

    async def communicate(self):
        await asyncio.sleep(30)
        return b"", b""

    def kill(self):
        self.killed = True

    async def wait(self):
        self.returncode = -9
        return self.returncode


async def _seed_sandbox(timeout_seconds: int = 1) -> tuple[int, int]:
    async with new_worker_session_context() as session:
        user = await UserRepository(session).create(
            f"sbx_timeout_{uuid4().hex}", "not-a-real-password-hash"
        )
        workspace = await WorkspaceRepository(session).create(user.id, "ws")
        project = await ProjectRepository(session).create(
            workspace.id, user.id, "proj"
        )
        sandbox = await SandboxRepository(session).create(
            project_id=project.id,
            user_id=user.id,
            runtime="python",
            command="while True: pass",
            files={"input.txt": "data"},
            environment={},
            timeout_seconds=timeout_seconds,
        )
        await session.commit()
        return user.id, sandbox.id


async def _delete_user(user_id: int) -> None:
    async with new_worker_session_context() as session:
        await session.execute(delete(User).where(User.id == user_id))
        await session.commit()


async def _load(sandbox_id: int) -> tuple[Sandbox, list[str]]:
    async with new_worker_session_context() as session:
        sandbox = await session.get(Sandbox, sandbox_id)
        events = await SandboxEventRepository(session).get_all_events(sandbox_id)
        return sandbox, [e.event_type for e in events]


def _patch_launcher(monkeypatch, tmp_path, process, removed):
    settings = get_settings()
    seccomp = tmp_path / "seccomp.json"
    seccomp.write_text("{}")
    monkeypatch.setattr(settings, "sandbox_seccomp_profile", str(seccomp))
    monkeypatch.setattr(settings, "sandbox_workspace_root", str(tmp_path / "root"))

    async def _create(*args, **kwargs):
        assert args[0] == "docker"
        return process

    async def _remove(name: str):
        removed.append(name)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _create)
    monkeypatch.setattr(tasks_module, "_remove_sandbox_container", _remove)


async def test_timeout_is_persisted_as_timed_out_with_event(monkeypatch, tmp_path):
    user_id, sandbox_id = await _seed_sandbox(timeout_seconds=1)
    process = _HangingProcess()
    removed: list[str] = []
    _patch_launcher(monkeypatch, tmp_path, process, removed)
    try:
        await tasks_module._process_sandbox_async(sandbox_id)

        sandbox, events = await _load(sandbox_id)
        assert sandbox.status == "timed_out"
        assert sandbox.stderr == "Execution timed out after 1 seconds"
        assert sandbox.exit_code is None
        assert sandbox.completed_at is not None
        assert events == ["sandbox_starting", "sandbox_started", "sandbox_timed_out"]
        assert "sandbox_failed" not in events

        # Container killed and removed; submitted files deleted.
        assert process.killed is True
        assert len(removed) == 1
        assert removed[0].startswith(f"ai-agent-sandbox-{sandbox_id}-")
        assert not any((tmp_path / "root").iterdir())
    finally:
        await _delete_user(user_id)


async def test_timeout_does_not_overwrite_a_concurrent_termination(
    monkeypatch, tmp_path
):
    """The user terminates while the container is being killed: the row
    stays ``terminated`` and no ``sandbox_timed_out`` event is appended."""
    user_id, sandbox_id = await _seed_sandbox(timeout_seconds=1)
    process = _HangingProcess()
    removed: list[str] = []
    _patch_launcher(monkeypatch, tmp_path, process, removed)

    async def _remove_and_terminate(name: str):
        removed.append(name)
        async with new_worker_session_context() as session:
            await SandboxRepository(session).terminate_sandbox(
                sandbox_id, datetime.utcnow()
            )
            await session.commit()

    monkeypatch.setattr(
        tasks_module, "_remove_sandbox_container", _remove_and_terminate
    )
    try:
        await tasks_module._process_sandbox_async(sandbox_id)

        sandbox, events = await _load(sandbox_id)
        assert sandbox.status == "terminated"
        assert "sandbox_timed_out" not in events
        assert "sandbox_failed" not in events
        assert len(removed) == 1
    finally:
        await _delete_user(user_id)


async def test_nonzero_exit_is_still_failed_not_timed_out(monkeypatch, tmp_path):
    """Guard against over-correction: an ordinary failure stays ``failed``."""
    user_id, sandbox_id = await _seed_sandbox(timeout_seconds=5)

    class _ExitingProcess(_HangingProcess):
        async def communicate(self):
            self.returncode = 3
            return b"", b"boom"

    removed: list[str] = []
    _patch_launcher(monkeypatch, tmp_path, _ExitingProcess(), removed)
    try:
        await tasks_module._process_sandbox_async(sandbox_id)

        sandbox, events = await _load(sandbox_id)
        assert sandbox.status == "failed"
        assert sandbox.exit_code == 3
        assert sandbox.stderr == "boom"
        assert events == ["sandbox_starting", "sandbox_started", "sandbox_failed"]
        assert removed == []
    finally:
        await _delete_user(user_id)

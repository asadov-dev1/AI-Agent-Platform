"""Real-PostgreSQL tests for the process_sandbox task deadline and the
per-sandbox Celery limits sent by the outbox dispatcher.

Docker is never invoked: the container process is a fake that never
finishes. The task deadline is shortened by replacing the derived limits,
so the real cancellation, cleanup and persistence paths run in seconds.
Each test creates and deletes only its own user.
"""
import asyncio
from uuid import uuid4

from sqlalchemy import delete

from app.core.config import get_settings
from app.core.sandbox_runtime import SandboxTaskLimits
from app.database.session import new_worker_session_context
from app.domain.sandbox.models import Sandbox
from app.domain.users.models import User
from app.repositories.outbox_repository import OutboxRepository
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

    def __init__(self):
        self.returncode = None
        self.kills = 0

    async def communicate(self):
        await asyncio.sleep(60)
        return b"", b""

    def kill(self):
        self.kills += 1

    async def wait(self):
        self.returncode = -9
        return self.returncode


async def _seed_sandbox(timeout_seconds: int, *, with_outbox: bool = False):
    async with new_worker_session_context() as session:
        user = await UserRepository(session).create(
            f"sbx_deadline_{uuid4().hex}", "not-a-real-password-hash"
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
        if with_outbox:
            await OutboxRepository(session).add(
                task_type="sandbox",
                sandbox_id=sandbox.id,
                payload={"sandbox_id": sandbox.id},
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


def _patch_launcher(monkeypatch, tmp_path, process, deadline_seconds: int):
    settings = get_settings()
    seccomp = tmp_path / "seccomp.json"
    seccomp.write_text("{}")
    monkeypatch.setattr(settings, "sandbox_seccomp_profile", str(seccomp))
    monkeypatch.setattr(settings, "sandbox_workspace_root", str(tmp_path / "root"))

    async def _create(*args, **kwargs):
        assert args[0] == "docker"
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _create)
    monkeypatch.setattr(
        tasks_module,
        "sandbox_task_time_limits",
        lambda _timeout: SandboxTaskLimits(
            deadline_seconds=deadline_seconds,
            soft_seconds=deadline_seconds + 30,
            hard_seconds=deadline_seconds + 60,
        ),
    )


async def test_task_deadline_cleans_up_and_records_timed_out(monkeypatch, tmp_path):
    """The launcher's own timeout never fires (it is far in the future), so
    only the task deadline can end the run."""
    user_id, sandbox_id = await _seed_sandbox(timeout_seconds=300)
    process = _HangingProcess()
    removed: list[str] = []
    _patch_launcher(monkeypatch, tmp_path, process, deadline_seconds=1)

    async def _remove(name: str):
        removed.append(name)

    monkeypatch.setattr(tasks_module, "_remove_sandbox_container", _remove)
    try:
        await asyncio.wait_for(
            tasks_module._process_sandbox_async(sandbox_id), timeout=20
        )

        sandbox, events = await _load(sandbox_id)
        assert sandbox.status == "timed_out"
        assert sandbox.stderr == "Execution timed out after 300 seconds"
        assert sandbox.completed_at is not None
        assert events == ["sandbox_starting", "sandbox_started", "sandbox_timed_out"]

        # Container killed and removed; submitted files deleted.
        assert process.kills == 1
        assert len(removed) == 1
        assert removed[0].startswith(f"ai-agent-sandbox-{sandbox_id}-")
        assert not any((tmp_path / "root").iterdir())
    finally:
        await _delete_user(user_id)


async def test_task_deadline_breaks_a_hung_cleanup_and_retries_it(
    monkeypatch, tmp_path
):
    """The container times out normally, but its removal hangs. The task
    deadline cancels the stuck removal, removal is attempted again, and the
    task still ends as ``timed_out`` with the workspace gone."""
    user_id, sandbox_id = await _seed_sandbox(timeout_seconds=1)
    process = _HangingProcess()
    removals: list[str] = []
    _patch_launcher(monkeypatch, tmp_path, process, deadline_seconds=2)

    async def _remove(name: str):
        removals.append(name)
        if len(removals) == 1:
            await asyncio.sleep(60)  # first attempt hangs

    monkeypatch.setattr(tasks_module, "_remove_sandbox_container", _remove)
    try:
        await asyncio.wait_for(
            tasks_module._process_sandbox_async(sandbox_id), timeout=20
        )

        sandbox, events = await _load(sandbox_id)
        assert sandbox.status == "timed_out"
        assert events == ["sandbox_starting", "sandbox_started", "sandbox_timed_out"]
        assert len(removals) == 2
        assert removals[0] == removals[1]
        assert process.kills == 2
        assert not any((tmp_path / "root").iterdir())
    finally:
        await _delete_user(user_id)


async def test_dispatcher_sends_limits_derived_from_the_stored_timeout(monkeypatch):
    short_user, short_id = await _seed_sandbox(timeout_seconds=1, with_outbox=True)
    max_user, max_id = await _seed_sandbox(timeout_seconds=300, with_outbox=True)
    calls: dict[int, dict] = {}

    def send_task(name, args, **options):
        if name == "app.workers.tasks.process_sandbox":
            calls[args[0]] = options

    monkeypatch.setattr(tasks_module.celery_app, "send_task", send_task)
    try:
        await tasks_module._process_outbox_async(limit=100)

        assert calls[short_id] == {"soft_time_limit": 61, "time_limit": 91}
        assert calls[max_id] == {"soft_time_limit": 360, "time_limit": 390}
        async with new_worker_session_context() as session:
            outbox = OutboxRepository(session)
            assert (await outbox.get_by_sandbox_id(short_id)).status == "delivered"
            assert (await outbox.get_by_sandbox_id(max_id)).status == "delivered"
    finally:
        await _delete_user(short_user)
        await _delete_user(max_user)

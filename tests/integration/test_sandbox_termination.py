"""Real-PostgreSQL tests for user termination of a sandbox.

Covered: terminating an active execution stops the container process and
removes the container and workspace; repeated termination is idempotent;
ownership is enforced; and ``terminated`` is never overwritten by a
failure, timeout, completion or reaper transition (nor the reverse).

The terminate route runs through the real app, real authentication and its
own database sessions (``independent_session_client``). The worker side is
the real ``_process_sandbox_async``. Docker is never invoked: the docker
CLI process and the container removal helper are fakes.
"""
import asyncio
from datetime import datetime
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from app.core.config import get_settings
from app.database.session import new_worker_session_context
from app.domain.sandbox.models import Sandbox
from app.domain.users.models import User
from app.repositories.sandbox_repository import (
    SandboxEventRepository,
    SandboxRepository,
)
from app.repositories.workspace_repository import (
    ProjectRepository,
    WorkspaceRepository,
)
from app.workers import tasks as tasks_module
from app.workers.sandbox_reaper import ABANDONED_ERROR

TERMINATED_STDERR = "Execution terminated by user"


class _FakeDocker:
    """Stand-in for the docker CLI process and the container it runs."""

    def __init__(self, exit_code: int | None = None, stderr: bytes = b""):
        self.returncode = None
        self.started = asyncio.Event()
        self.killed = False
        self.launches = 0
        self.removed: list[str] = []
        self._exit_code = exit_code
        self._stderr = stderr
        self.before_exit = None  # optional async hook run just before exit

    async def communicate(self):
        self.started.set()
        if self._exit_code is None:
            await asyncio.sleep(60)  # runs until killed
        if self.before_exit is not None:
            await self.before_exit()
        self.returncode = self._exit_code
        return b"", self._stderr

    def kill(self):
        self.killed = True

    async def wait(self):
        self.returncode = -9
        return self.returncode


@pytest.fixture
def docker(monkeypatch, tmp_path):
    fake = _FakeDocker()
    settings = get_settings()
    seccomp = tmp_path / "seccomp.json"
    seccomp.write_text("{}")
    monkeypatch.setattr(settings, "sandbox_seccomp_profile", str(seccomp))
    monkeypatch.setattr(settings, "sandbox_workspace_root", str(tmp_path / "root"))
    monkeypatch.setattr(tasks_module, "SANDBOX_TERMINATION_POLL_SECONDS", 0.05)

    async def _create(*args, **kwargs):
        assert args[0] == "docker"
        fake.launches += 1
        return fake

    async def _remove(name: str):
        fake.removed.append(name)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _create)
    monkeypatch.setattr(tasks_module, "_remove_sandbox_container", _remove)
    fake.workspace_root = tmp_path / "root"
    return fake


async def _register(client, prefix: str = "term") -> tuple[int, dict]:
    username = f"{prefix}_{uuid4().hex[:16]}"
    creds = {"username": username, "password": "hunter22222"}
    assert (await client.post("/api/v1/auth/register", json=creds)).status_code < 300
    login = await client.post("/api/v1/auth/login", json=creds)
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    async with new_worker_session_context() as session:
        user_id = (
            await session.execute(select(User.id).where(User.username == username))
        ).scalar_one()
    return user_id, headers


async def _seed_sandbox(
    user_id: int,
    status: str = "queued",
    timeout_seconds: int = 30,
    idle_seconds: float = 0,
) -> int:
    async with new_worker_session_context() as session:
        workspace = await WorkspaceRepository(session).create(user_id, "ws")
        project = await ProjectRepository(session).create(workspace.id, user_id, "proj")
        sandbox = await SandboxRepository(session).create(
            project_id=project.id,
            user_id=user_id,
            runtime="python",
            command="while True: pass",
            files={"input.txt": "data"},
            environment={},
            timeout_seconds=timeout_seconds,
        )
        # Raw SQL: bypasses the ORM onupdate so updated_at can be back-dated.
        await session.execute(
            text(
                "UPDATE sandboxes SET status = :status, "
                "updated_at = now() - make_interval(secs => :idle) WHERE id = :id"
            ),
            {"status": status, "idle": idle_seconds, "id": sandbox.id},
        )
        await session.commit()
        return sandbox.id


async def _load(sandbox_id: int) -> tuple[Sandbox, list[str]]:
    async with new_worker_session_context() as session:
        sandbox = await session.get(Sandbox, sandbox_id)
        events = await SandboxEventRepository(session).get_all_events(sandbox_id)
        return sandbox, [e.event_type for e in events]


async def _terminate_directly(sandbox_id: int) -> bool:
    """What the terminate route commits, from an independent connection."""
    async with new_worker_session_context() as session:
        done = await SandboxRepository(session).terminate_sandbox(
            sandbox_id, datetime.utcnow()
        )
        await session.commit()
        return done


def _terminate_url(sandbox_id: int) -> str:
    return f"/api/v1/sandbox/{sandbox_id}/terminate"


# --------------------------------------------------------------------------
# Active termination and cleanup
# --------------------------------------------------------------------------


async def test_terminating_a_running_sandbox_stops_and_removes_the_container(
    independent_session_client, docker
):
    client = independent_session_client
    user_id, headers = await _register(client)
    sandbox_id = await _seed_sandbox(user_id, timeout_seconds=30)

    worker = asyncio.create_task(tasks_module._process_sandbox_async(sandbox_id))
    await asyncio.wait_for(docker.started.wait(), timeout=10)
    # The container is running and its workspace exists on disk.
    assert (await _load(sandbox_id))[0].status == "running"
    assert len(list(docker.workspace_root.iterdir())) == 1
    assert docker.killed is False

    resp = await client.post(_terminate_url(sandbox_id), headers=headers)
    assert resp.status_code == 200
    assert resp.json()["status"] == "terminated"

    # Far inside the 30 s execution timeout: the worker reacted to the
    # termination, not to its deadline.
    await asyncio.wait_for(worker, timeout=5)

    assert docker.killed is True
    assert len(docker.removed) == 1
    assert docker.removed[0].startswith(f"ai-agent-sandbox-{sandbox_id}-")
    assert list(docker.workspace_root.iterdir()) == []

    sandbox, events = await _load(sandbox_id)
    assert sandbox.status == "terminated"
    assert sandbox.stderr == TERMINATED_STDERR
    assert sandbox.completed_at is not None
    assert events == ["sandbox_starting", "sandbox_started", "sandbox_terminated"]


async def test_terminating_a_queued_sandbox_means_it_is_never_launched(
    independent_session_client, docker
):
    client = independent_session_client
    user_id, headers = await _register(client)
    sandbox_id = await _seed_sandbox(user_id)

    resp = await client.post(_terminate_url(sandbox_id), headers=headers)
    assert resp.status_code == 200

    await tasks_module._process_sandbox_async(sandbox_id)

    sandbox, events = await _load(sandbox_id)
    assert sandbox.status == "terminated"
    assert events == ["sandbox_terminated"]
    assert docker.launches == 0
    assert not docker.workspace_root.exists()


async def test_termination_between_claim_and_start_launches_nothing(
    independent_session_client, docker, monkeypatch
):
    """The row is terminated after the worker claimed it ('starting') but
    before it is marked running: the worker must not flip it back."""
    user_id, _ = await _register(independent_session_client)
    sandbox_id = await _seed_sandbox(user_id)

    real_mark_running = SandboxRepository.mark_running

    async def _terminate_then_mark_running(self, sid: int) -> bool:
        assert await _terminate_directly(sid) is True
        return await real_mark_running(self, sid)

    monkeypatch.setattr(
        SandboxRepository, "mark_running", _terminate_then_mark_running
    )

    await tasks_module._process_sandbox_async(sandbox_id)

    sandbox, events = await _load(sandbox_id)
    assert sandbox.status == "terminated"
    assert "sandbox_started" not in events
    assert docker.launches == 0
    assert not docker.workspace_root.exists()


# --------------------------------------------------------------------------
# Repeated termination, terminal states, ownership
# --------------------------------------------------------------------------


async def test_repeated_termination_is_idempotent(independent_session_client, docker):
    client = independent_session_client
    user_id, headers = await _register(client)
    sandbox_id = await _seed_sandbox(user_id, status="running")

    first = await client.post(_terminate_url(sandbox_id), headers=headers)
    second = await client.post(_terminate_url(sandbox_id), headers=headers)

    assert first.status_code == 200 and second.status_code == 200
    assert second.json()["status"] == "terminated"
    # The second call changed nothing: same timestamp, still one event.
    assert second.json()["completed_at"] == first.json()["completed_at"]
    _, events = await _load(sandbox_id)
    assert events == ["sandbox_terminated"]


async def test_concurrent_terminations_record_exactly_one_event(
    independent_session_client, docker
):
    client = independent_session_client
    user_id, headers = await _register(client)
    sandbox_id = await _seed_sandbox(user_id, status="running")

    responses = await asyncio.gather(
        *(client.post(_terminate_url(sandbox_id), headers=headers) for _ in range(5))
    )

    assert [r.status_code for r in responses] == [200] * 5
    sandbox, events = await _load(sandbox_id)
    assert sandbox.status == "terminated"
    assert events == ["sandbox_terminated"]


@pytest.mark.parametrize("status", ["completed", "failed", "timed_out"])
async def test_a_finished_sandbox_cannot_be_terminated(
    independent_session_client, docker, status
):
    client = independent_session_client
    user_id, headers = await _register(client)
    sandbox_id = await _seed_sandbox(user_id, status=status)

    resp = await client.post(_terminate_url(sandbox_id), headers=headers)

    assert resp.status_code == 422
    sandbox, events = await _load(sandbox_id)
    assert sandbox.status == status
    assert sandbox.stderr is None
    assert events == []


async def test_another_user_cannot_terminate_the_sandbox(
    independent_session_client, docker
):
    client = independent_session_client
    owner_id, _ = await _register(client, "owner")
    _, intruder_headers = await _register(client, "intruder")
    sandbox_id = await _seed_sandbox(owner_id, status="running")

    resp = await client.post(_terminate_url(sandbox_id), headers=intruder_headers)
    unauthenticated = await client.post(_terminate_url(sandbox_id))

    assert resp.status_code == 404
    assert unauthenticated.status_code in (401, 403)
    sandbox, events = await _load(sandbox_id)
    assert sandbox.status == "running"
    assert events == []


# --------------------------------------------------------------------------
# Races: terminated must survive failure, timeout, completion and the reaper
# --------------------------------------------------------------------------


@pytest.mark.parametrize("exit_code", [0, 3], ids=["completed", "failed"])
async def test_termination_is_not_overwritten_when_the_process_exits(
    independent_session_client, docker, exit_code
):
    """The termination commits just before the container exits by itself:
    neither 'completed' nor 'failed' may replace 'terminated'."""
    user_id, _ = await _register(independent_session_client)
    sandbox_id = await _seed_sandbox(user_id)
    docker._exit_code = exit_code
    docker._stderr = b"boom"

    async def _terminate():
        assert await _terminate_directly(sandbox_id) is True

    docker.before_exit = _terminate

    await tasks_module._process_sandbox_async(sandbox_id)

    sandbox, events = await _load(sandbox_id)
    assert sandbox.status == "terminated"
    assert sandbox.stderr == TERMINATED_STDERR
    assert sandbox.exit_code is None
    assert "sandbox_failed" not in events and "sandbox_completed" not in events
    assert list(docker.workspace_root.iterdir()) == []


async def test_termination_is_not_overwritten_by_a_worker_internal_error(
    independent_session_client, docker, monkeypatch
):
    user_id, _ = await _register(independent_session_client)
    sandbox_id = await _seed_sandbox(user_id)

    async def _terminate_then_crash(sandbox, workspace):
        assert await _terminate_directly(sandbox_id) is True
        raise RuntimeError("launcher exploded")

    monkeypatch.setattr(
        tasks_module, "_run_sandbox_in_container", _terminate_then_crash
    )

    await tasks_module._process_sandbox_async(sandbox_id)

    sandbox, events = await _load(sandbox_id)
    assert sandbox.status == "terminated"
    assert sandbox.stderr == TERMINATED_STDERR
    assert "sandbox_failed" not in events


async def test_termination_is_not_overwritten_by_a_simultaneous_timeout(
    independent_session_client, docker, monkeypatch
):
    """The execution deadline fires and, while the container is being
    removed, the user terminates: 'timed_out' must not be recorded."""
    user_id, _ = await _register(independent_session_client)
    sandbox_id = await _seed_sandbox(user_id, timeout_seconds=1)
    # Keep the poller out of the way so the timeout path is the one taken.
    monkeypatch.setattr(tasks_module, "SANDBOX_TERMINATION_POLL_SECONDS", 30)

    async def _remove_and_terminate(name: str):
        docker.removed.append(name)
        assert await _terminate_directly(sandbox_id) is True

    monkeypatch.setattr(
        tasks_module, "_remove_sandbox_container", _remove_and_terminate
    )

    await tasks_module._process_sandbox_async(sandbox_id)

    sandbox, events = await _load(sandbox_id)
    assert sandbox.status == "terminated"
    assert sandbox.stderr == TERMINATED_STDERR
    assert "sandbox_timed_out" not in events
    assert docker.killed is True and len(docker.removed) == 1


async def test_no_transition_can_leave_terminated(independent_session_client, docker):
    """Every other writer's transition is a no-op on a terminated row."""
    user_id, _ = await _register(independent_session_client)
    sandbox_id = await _seed_sandbox(user_id, status="running")
    assert await _terminate_directly(sandbox_id) is True

    now = datetime.utcnow()
    async with new_worker_session_context() as session:
        repo = SandboxRepository(session)
        assert await repo.fail_sandbox(sandbox_id, now, "late failure", 1) is False
        assert await repo.timeout_sandbox(sandbox_id, now) is False
        assert await repo.complete_sandbox(sandbox_id, now, 0, "out", "") is False
        assert await repo.mark_running(sandbox_id) is False
        assert await repo.claim_starting(sandbox_id, now) is False
        assert await repo.terminate_sandbox(sandbox_id, now) is False
        await session.commit()

    sandbox, _ = await _load(sandbox_id)
    assert sandbox.status == "terminated"
    assert sandbox.stderr == TERMINATED_STDERR
    assert sandbox.exit_code is None and sandbox.stdout is None


async def test_reaper_does_not_fail_a_terminated_sandbox(
    independent_session_client, docker
):
    """A row far past the reaper deadline that the user terminated stays
    terminated, including when the termination is still uncommitted (row
    locked) while the reaper pass runs."""
    user_id, _ = await _register(independent_session_client)
    committed_id = await _seed_sandbox(user_id, status="running", idle_seconds=3600)
    in_flight_id = await _seed_sandbox(user_id, status="running", idle_seconds=3600)
    assert await _terminate_directly(committed_id) is True

    async with new_worker_session_context() as terminating:
        # Termination holds the row lock; it has not committed yet.
        assert await SandboxRepository(terminating).terminate_sandbox(
            in_flight_id, datetime.utcnow()
        )
        async with new_worker_session_context() as reaper:
            failed = await asyncio.wait_for(
                SandboxRepository(reaper).fail_abandoned(120.0, 50, ABANDONED_ERROR),
                timeout=10,
            )
            await reaper.commit()
        await terminating.commit()

    assert committed_id not in failed and in_flight_id not in failed
    for sandbox_id in (committed_id, in_flight_id):
        sandbox, events = await _load(sandbox_id)
        assert sandbox.status == "terminated"
        assert sandbox.stderr == TERMINATED_STDERR
        assert "sandbox_failed" not in events


async def test_termination_after_the_reaper_failed_the_row_is_rejected(
    independent_session_client, docker
):
    client = independent_session_client
    user_id, headers = await _register(client)
    sandbox_id = await _seed_sandbox(user_id, status="running", idle_seconds=3600)

    async with new_worker_session_context() as session:
        failed = await SandboxRepository(session).fail_abandoned(
            120.0, 50, ABANDONED_ERROR
        )
        await session.commit()
    assert sandbox_id in failed

    resp = await client.post(_terminate_url(sandbox_id), headers=headers)

    assert resp.status_code == 422
    sandbox, events = await _load(sandbox_id)
    assert sandbox.status == "failed"
    assert sandbox.stderr == ABANDONED_ERROR
    assert "sandbox_terminated" not in events

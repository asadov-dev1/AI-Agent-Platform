"""Real-PostgreSQL regression tests for the orphan sandbox reaper
(``app/workers/sandbox_reaper.py``).

Docker is never invoked: the container listing and the removal helper are
fakes. Staleness is produced by back-dating ``updated_at`` directly, since
the reaper compares against the database clock. Each test creates and
deletes only its own user (cascading to workspace/project/sandbox rows).
"""
import os
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import delete, text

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
from app.workers import sandbox_reaper
from app.workers.celery_app import celery_app
from app.workers.sandbox_reaper import (
    ABANDONED_ERROR,
    SandboxContainer,
    parse_container_listing,
    reap_orphan_sandboxes,
)

GRACE = 120.0


async def _seed(status: str, idle_seconds: float, timeout_seconds: int = 30) -> tuple[int, int]:
    """A sandbox in ``status`` whose last row update was ``idle_seconds`` ago."""
    async with new_worker_session_context() as session:
        user = await UserRepository(session).create(
            f"sbx_reaper_{uuid4().hex}", "not-a-real-password-hash"
        )
        workspace = await WorkspaceRepository(session).create(user.id, "ws")
        project = await ProjectRepository(session).create(workspace.id, user.id, "proj")
        sandbox = await SandboxRepository(session).create(
            project_id=project.id,
            user_id=user.id,
            runtime="python",
            command="print(1)",
            files={},
            environment={},
            timeout_seconds=timeout_seconds,
        )
        # Raw SQL: bypasses the ORM onupdate so updated_at stays back-dated.
        await session.execute(
            text(
                "UPDATE sandboxes SET status = :status, "
                "updated_at = now() - make_interval(secs => :idle) WHERE id = :id"
            ),
            {"status": status, "idle": idle_seconds, "id": sandbox.id},
        )
        await session.commit()
        return user.id, sandbox.id


async def _delete_users(*user_ids: int) -> None:
    async with new_worker_session_context() as session:
        await session.execute(delete(User).where(User.id.in_(user_ids)))
        await session.commit()


async def _load(sandbox_id: int) -> tuple[Sandbox, list]:
    async with new_worker_session_context() as session:
        sandbox = await session.get(Sandbox, sandbox_id)
        events = await SandboxEventRepository(session).get_all_events(sandbox_id)
        return sandbox, events


@pytest.fixture
def reaper_env(monkeypatch, tmp_path):
    """Isolated workspace root, fixed grace, and a fake Docker."""
    settings = get_settings()
    root = tmp_path / "workspaces"
    root.mkdir()
    monkeypatch.setattr(settings, "sandbox_workspace_root", str(root))
    monkeypatch.setattr(settings, "sandbox_reaper_grace_seconds", GRACE)

    class Env:
        workspace_root = root
        containers: list[SandboxContainer] = []
        removed: list[str] = []
        docker_down = False

        async def list_containers(self):
            if self.docker_down:
                raise RuntimeError("docker ps failed: connection refused")
            return list(self.containers)

        async def remove(self, name: str) -> None:
            self.removed.append(name)

    env = Env()
    env.containers, env.removed = [], []
    monkeypatch.setattr(sandbox_reaper, "list_sandbox_containers", env.list_containers)
    return env


def _container(sandbox_id: int, age_seconds: float) -> SandboxContainer:
    return SandboxContainer(
        name=f"ai-agent-sandbox-{sandbox_id}-{uuid4().hex[:12]}",
        sandbox_id=sandbox_id,
        created_at=datetime.now(timezone.utc) - timedelta(seconds=age_seconds),
    )


@pytest.mark.parametrize("status", ["starting", "running"])
async def test_abandoned_row_is_failed_with_event(reaper_env, status):
    user_id, sandbox_id = await _seed(status, idle_seconds=30 + GRACE + 5)
    try:
        report = await reap_orphan_sandboxes(reaper_env.remove)

        sandbox, events = await _load(sandbox_id)
        assert report.rows_failed >= 1 and report.errors == 0
        assert sandbox.status == "failed"
        assert sandbox.stderr == ABANDONED_ERROR
        assert sandbox.completed_at is not None
        assert [e.event_type for e in events] == ["sandbox_failed"]
        assert events[0].payload["error_type"] == "SandboxAbandoned"

        # Idempotent: a second pass finds nothing and appends nothing.
        await reap_orphan_sandboxes(reaper_env.remove)
        _, events = await _load(sandbox_id)
        assert len(events) == 1
    finally:
        await _delete_users(user_id)


async def test_live_and_terminal_rows_are_never_touched(reaper_env):
    """Inside timeout + grace a running row belongs to a live worker; queued
    rows belong to the outbox; terminal rows are final."""
    seeded = [
        await _seed("running", idle_seconds=30 + GRACE - 20),
        # Long timeout: idle past the default deadline but inside its own.
        await _seed("running", idle_seconds=200, timeout_seconds=300),
        await _seed("queued", idle_seconds=3600),
        await _seed("terminated", idle_seconds=3600),
        await _seed("completed", idle_seconds=3600),
    ]
    expected = ["running", "running", "queued", "terminated", "completed"]
    try:
        await reap_orphan_sandboxes(reaper_env.remove)
        for (_, sandbox_id), status in zip(seeded, expected):
            sandbox, events = await _load(sandbox_id)
            assert sandbox.status == status
            assert events == []
    finally:
        await _delete_users(*(u for u, _ in seeded))


async def test_only_containers_past_their_deadline_are_removed(reaper_env):
    user_id, sandbox_id = await _seed("running", idle_seconds=1, timeout_seconds=30)
    missing_id = 2**31 - 2  # no such row
    orphan = _container(sandbox_id, age_seconds=30 + GRACE + 5)
    live = _container(sandbox_id, age_seconds=30 + GRACE - 20)
    rowless_orphan = _container(missing_id, age_seconds=300 + GRACE + 5)
    # A row-less container is held to the maximum timeout, not the default.
    rowless_young = _container(missing_id, age_seconds=30 + GRACE + 5)
    reaper_env.containers = [live, rowless_young, orphan, rowless_orphan]
    try:
        report = await reap_orphan_sandboxes(reaper_env.remove)

        assert sorted(reaper_env.removed) == sorted([orphan.name, rowless_orphan.name])
        assert report.containers_removed == 2 and report.errors == 0
    finally:
        await _delete_users(user_id)


async def test_docker_outage_does_not_block_row_recovery(reaper_env):
    user_id, sandbox_id = await _seed("running", idle_seconds=30 + GRACE + 5)
    reaper_env.docker_down = True
    try:
        report = await reap_orphan_sandboxes(reaper_env.remove)

        sandbox, _ = await _load(sandbox_id)
        assert sandbox.status == "failed"
        assert report.errors == 1 and report.containers_removed == 0
        assert reaper_env.removed == []
    finally:
        await _delete_users(user_id)


_REAL_LIST_SANDBOX_CONTAINERS = sandbox_reaper.list_sandbox_containers


async def test_hung_docker_cli_times_out_without_removing_anything(
    reaper_env, monkeypatch, tmp_path
):
    """Regression for the production ``errors: 1`` passes (2026-11-18..21).

    Each was ``docker ps`` exceeding SANDBOX_CLEANUP_PROBE_TIMEOUT_SECONDS
    while the host Docker daemon was stalled. This runs the real
    ``list_sandbox_containers`` against a ``docker`` that never answers and
    asserts the pass fails closed: the error is counted, no container is
    removed, the hung CLI process is killed, and the row and workspace
    steps still run.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    pid_file = tmp_path / "docker.pid"
    fake_docker = bin_dir / "docker"
    fake_docker.write_text(f'#!/bin/sh\necho $$ > "{pid_file}"\nexec sleep 30\n')
    fake_docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(sandbox_reaper, "SANDBOX_CLEANUP_PROBE_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(
        sandbox_reaper, "list_sandbox_containers", _REAL_LIST_SANDBOX_CONTAINERS
    )

    with pytest.raises(TimeoutError):
        await sandbox_reaper.list_sandbox_containers()
    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)  # killed and reaped, not left running

    user_id, sandbox_id = await _seed("running", idle_seconds=30 + GRACE + 5)
    stale = reaper_env.workspace_root / "sandbox_11_hung000"
    stale.mkdir()
    old = time.time() - (300 + GRACE + 60)
    os.utime(stale, (old, old))
    try:
        started = time.monotonic()
        report = await reap_orphan_sandboxes(reaper_env.remove)

        assert time.monotonic() - started < 10
        assert report.errors == 1 and report.containers_removed == 0
        assert reaper_env.removed == []
        sandbox, _ = await _load(sandbox_id)
        assert sandbox.status == "failed"
        assert report.workspaces_removed == 1 and not stale.exists()
    finally:
        await _delete_users(user_id)


async def test_only_stale_sandbox_workspaces_are_removed(reaper_env):
    root = reaper_env.workspace_root
    old = time.time() - (300 + GRACE + 60)

    stale = root / "sandbox_7_abc123"
    fresh = root / "sandbox_8_def456"
    foreign = root / "not-a-sandbox-dir"
    outside = root.parent / "outside"
    for directory in (stale, fresh, foreign, outside):
        directory.mkdir()
        (directory / "input.txt").write_text("data")
    link = root / "sandbox_9_link000"
    link.symlink_to(outside, target_is_directory=True)
    for path in (stale, foreign):
        os.utime(path, (old, old))
    os.utime(link, (old, old), follow_symlinks=False)

    report = await reap_orphan_sandboxes(reaper_env.remove)

    assert report.workspaces_removed == 1 and report.errors == 0
    assert not stale.exists()
    assert fresh.is_dir() and foreign.is_dir()
    assert link.is_symlink() and (outside / "input.txt").exists()


def test_container_listing_accepts_only_exact_sandbox_names():
    listing = "\n".join(
        [
            "ai-agent-sandbox-42-0123456789ab\t2026-11-15 01:16:47 +0500 +05",
            "ai-agent-platform-sandbox-worker-1\t2026-11-15 01:16:47 +0500 +05",
            "other-ai-agent-sandbox-42-0123456789ab\t2026-11-15 01:16:47 +0500 +05",
            "ai-agent-sandbox-42-0123456789ab-extra\t2026-11-15 01:16:47 +0500 +05",
            "ai-agent-sandbox-x-0123456789ab\t2026-11-15 01:16:47 +0500 +05",
            "ai-agent-sandbox-43-0123456789ab\tnot a timestamp",
            # Beyond the 32-bit id range: cannot be one of ours.
            "ai-agent-sandbox-2147483648-0123456789ab\t2026-11-15 01:16:47 +0500 +05",
            "",
        ]
    )
    parsed = parse_container_listing(listing)

    assert [(c.name, c.sandbox_id) for c in parsed] == [
        ("ai-agent-sandbox-42-0123456789ab", 42)
    ]
    assert parsed[0].created_at == datetime(
        2026, 11, 14, 20, 16, 47, tzinfo=timezone.utc
    )


def test_reaper_is_scheduled_on_the_sandbox_queue():
    settings = get_settings()
    entry = celery_app.conf.beat_schedule["reap-orphan-sandboxes"]

    assert entry["task"] == "app.workers.tasks.reap_orphan_sandboxes"
    assert entry["task"] in celery_app.tasks
    assert entry["options"]["queue"] == "sandbox"
    assert entry["options"]["expires"] == settings.sandbox_reaper_interval_seconds * 2
    assert celery_app.conf.task_routes[entry["task"]] == {"queue": "sandbox"}


async def test_listing_is_scoped_to_this_deployment_on_a_real_daemon(monkeypatch):
    """Two deployments on one Docker host must not see each other's containers.

    Starts three throwaway containers with valid sandbox names on the real
    daemon: one labelled for this deployment, one for another deployment and
    one unlabelled (pre-label image). Only the first may be listed. Uses the
    local alpine image (never pulled) and removes only these containers.
    """
    import shutil
    import subprocess
    if shutil.which("docker") is None or subprocess.run(
        ["docker", "image", "inspect", "alpine"], capture_output=True).returncode != 0:
        pytest.skip("docker or the local alpine image is unavailable")
    monkeypatch.setattr(get_settings(), "sandbox_instance_id", "reaper-scope-test")
    tag = uuid4().hex[:6]
    names = {
        "ours": f"ai-agent-sandbox-2147480001-{tag}000001",
        "other": f"ai-agent-sandbox-2147480002-{tag}000002",
        "unlabelled": f"ai-agent-sandbox-2147480003-{tag}000003",
    }
    labels = {"ours": ["--label", "ai-agent.sandbox.instance=reaper-scope-test"],
              "other": ["--label", "ai-agent.sandbox.instance=some-other-deployment"],
              "unlabelled": []}
    try:
        for k, name in names.items():
            subprocess.run(["docker", "run", "-d", "--rm", "--network", "none", "--name", name, *labels[k],
                            "alpine", "sleep", "60"], check=True, capture_output=True, timeout=60)
        listed = {c.name for c in await _REAL_LIST_SANDBOX_CONTAINERS()}
        assert names["ours"] in listed
        assert names["other"] not in listed and names["unlabelled"] not in listed
    finally:
        subprocess.run(["docker", "rm", "-f", *names.values()], capture_output=True, timeout=60)

"""Security regressions for sandbox launch, seccomp policy and Compose wiring.

These tests are static/unit-level: they never launch a container and never
touch host AppArmor or the Docker socket. Host-side confinement therefore
remains unproven (C4 stays blocked); what is proven here is that the
repository fails closed and emits the expected hardened configuration.
"""
import asyncio
import json
import re
import stat
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.core.config import get_settings
from app.domain.sandbox.models import Sandbox
from app.schemas.sandbox import SandboxCreateRequest
from app.workers import tasks
from app.workers.tasks import (
    _build_docker_run_args,
    _prepare_sandbox_workspace,
    _redact_docker_args,
    _run_sandbox_in_container,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SECCOMP = REPO_ROOT / "app" / "sandbox" / "seccomp-profile.json"
COMPOSE = REPO_ROOT / "docker-compose.yml"


def _sandbox(**overrides) -> Sandbox:
    values = {
        "id": 7,
        "project_id": 1,
        "user_id": 1,
        "status": "queued",
        "runtime": "python",
        "command": "print('hello')",
        "files": {},
        "environment": {},
        "cpu_limit": 1.0,
        "memory_limit_mb": 128,
        "timeout_seconds": 1,
        "max_output_bytes": 64 * 1024,
    }
    values.update(overrides)
    return Sandbox(**values)


def _set_settings(monkeypatch, **overrides):
    settings = get_settings()
    for name, value in overrides.items():
        monkeypatch.setattr(settings, name, value)
    return settings


# ---------------------------------------------------------------------------
# seccomp profile
# ---------------------------------------------------------------------------


def _seccomp():
    return json.loads(SECCOMP.read_text(encoding="utf-8"))


def test_seccomp_is_valid_json_and_deny_by_default():
    profile = _seccomp()
    assert profile["defaultAction"] == "SCMP_ACT_ERRNO"
    assert "SCMP_ARCH_X86_64" in profile["architectures"]
    assert isinstance(profile["syscalls"], list) and profile["syscalls"]


def test_seccomp_has_no_duplicates_or_conflicting_names():
    profile = _seccomp()
    seen: set[str] = set()
    for rule in profile["syscalls"]:
        names = rule["names"]
        assert len(names) == len(set(names)), "duplicate syscall in one rule"
        overlap = seen & set(names)
        assert not overlap, f"syscall appears in multiple rules: {sorted(overlap)}"
        seen |= set(names)


def test_seccomp_explicitly_denies_high_risk_syscalls():
    profile = _seccomp()
    denied = {
        name
        for rule in profile["syscalls"]
        if rule["action"] == "SCMP_ACT_ERRNO"
        for name in rule["names"]
    }
    required = {
        "mount",
        "umount2",
        "pivot_root",
        "chroot",
        "ptrace",
        "process_vm_readv",
        "process_vm_writev",
        "pidfd_getfd",
        "bpf",
        "perf_event_open",
        "userfaultfd",
        "keyctl",
        "add_key",
        "unshare",
        "setns",
        "io_uring_setup",
        "init_module",
        "finit_module",
        "delete_module",
        "kexec_load",
        "reboot",
        "swapon",
        "settimeofday",
        "clock_settime",
        "syslog",
        "open_by_handle_at",
        "name_to_handle_at",
    }
    assert required <= denied, f"not explicitly denied: {sorted(required - denied)}"


def test_seccomp_allows_normal_python_node_runtime_calls():
    profile = _seccomp()
    allowed = {
        name
        for rule in profile["syscalls"]
        if rule["action"] == "SCMP_ACT_ALLOW"
        for name in rule["names"]
    }
    required = {
        "read",
        "write",
        "openat",
        "close",
        "mmap",
        "execve",
        "clone",
        "clone3",
        "fork",
        "wait4",
        "getrandom",
        "rseq",
        "membarrier",
        "openat2",
        "futex",
        "futex_wait",
        "futex_wake",
        "close_range",
        "getdents64",
        "epoll_create1",
        "eventfd2",
        "prlimit64",
    }
    assert required <= allowed, f"runtime calls not allowed: {sorted(required - allowed)}"
    # Networking is denied implicitly (and by --network=none).
    assert "socket" not in allowed


def test_seccomp_allowlist_is_bounded():
    profile = _seccomp()
    allowed = {
        name
        for rule in profile["syscalls"]
        if rule["action"] == "SCMP_ACT_ALLOW"
        for name in rule["names"]
    }
    # A reviewable allowlist, not a permissive copy of every syscall.
    assert len(allowed) <= 220
    assert "mount" not in allowed
    assert "ptrace" not in allowed


# ---------------------------------------------------------------------------
# docker run arguments
# ---------------------------------------------------------------------------


def _run_args(monkeypatch, tmp_path, **sandbox_overrides) -> tuple[Sandbox, Path, list[str]]:
    _set_settings(
        monkeypatch,
        sandbox_seccomp_profile="/etc/docker/seccomp-profile.json",
        sandbox_apparmor_profile="docker-sandbox",
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    sandbox = _sandbox(**sandbox_overrides)
    return sandbox, workspace, _build_docker_run_args(sandbox, workspace)


def _value_after(args: list[str], flag: str) -> str:
    assert flag in args, f"{flag} missing"
    return args[args.index(flag) + 1]


def test_docker_run_args_enforce_isolation_flags(monkeypatch, tmp_path):
    sandbox, workspace, args = _run_args(monkeypatch, tmp_path)

    assert args[:2] == ["docker", "run"]
    assert "--rm" in args
    assert "--read-only" in args
    assert _value_after(args, "--network") == "none"
    assert _value_after(args, "--cap-drop") == "ALL"
    assert _value_after(args, "--user") == "1000:1000"
    assert _value_after(args, "--pids-limit") == "64"
    assert _value_after(args, "--memory") == "128m"
    # No swap fallback: --memory-swap must equal --memory.
    assert _value_after(args, "--memory-swap") == _value_after(args, "--memory")
    assert _value_after(args, "--ulimit") == "core=0:0"
    assert "nofile=1024:1024" in args
    assert _value_after(args, "--stop-timeout") == "1"
    assert _value_after(args, "--log-driver") == "none"
    assert "--init" in args
    assert _value_after(args, "--name").startswith("ai-agent-sandbox-7-")
    assert "--privileged" not in args

    security_opts = [args[i + 1] for i, a in enumerate(args) if a == "--security-opt"]
    assert "no-new-privileges:true" in security_opts
    assert "seccomp=/etc/docker/seccomp-profile.json" in security_opts
    assert "apparmor=docker-sandbox" in security_opts

    tmpfs = _value_after(args, "--tmpfs")
    for option in ("nosuid", "nodev", "noexec"):
        assert option in tmpfs
    # Scratch must be /tmp (the AppArmor profile allows writes only there)
    # and owned by the sandbox user, or the non-root process cannot write.
    assert tmpfs.startswith("/tmp:")
    for option in ("rw", "uid=1000", "gid=1000", "mode=0700"):
        assert option in tmpfs.split(":", 1)[1].split(",")
    assert args.count("--tmpfs") == 1
    assert not any(a.startswith("/workspace:") for a in args)


def test_docker_run_args_mount_the_workspace_read_only_without_v(monkeypatch, tmp_path):
    _, workspace, args = _run_args(monkeypatch, tmp_path)

    # `-v` would silently create a root-owned host directory; --mount fails
    # closed when the source is absent.
    assert "-v" not in args
    assert "--volume" not in args
    mount = _value_after(args, "--mount")
    assert f"source={workspace.resolve()}" in mount
    assert "target=/workspace/src" in mount
    assert mount.endswith("readonly=true")
    assert _value_after(args, "--workdir") == "/workspace/src"


def test_docker_run_args_use_the_expected_image_and_command(monkeypatch, tmp_path):
    _, _, args = _run_args(monkeypatch, tmp_path)
    assert args[-3:] == ["python:3.12-slim", "-c", "print('hello')"]
    assert _value_after(args, "--entrypoint") == "/usr/local/bin/python3"

    _, _, node_args = _run_args(
        monkeypatch, tmp_path, runtime="node", command="console.log(1)"
    )
    assert node_args[-3:] == ["node:20-slim", "-e", "console.log(1)"]
    # node:20-slim's ENTRYPOINT is a /bin/sh wrapper the AppArmor profile
    # refuses to execute, so the interpreter must be the entrypoint itself.
    assert _value_after(node_args, "--entrypoint") == "/usr/local/bin/node"


def test_docker_run_args_node_keeps_every_isolation_flag(monkeypatch, tmp_path):
    """The node runtime differs from python only in image and interpreter."""
    _, _, py_args = _run_args(monkeypatch, tmp_path)
    _, _, node_args = _run_args(
        monkeypatch, tmp_path, runtime="node", command="console.log(1)"
    )

    def hardening(args: list[str]) -> list[str]:
        body = args[: args.index("--mount")]
        for flag in ("--name", "--entrypoint"):
            i = body.index(flag)
            del body[i : i + 2]
        return body

    assert hardening(node_args) == hardening(py_args)
    assert _value_after(node_args, "--user") == "1000:1000"
    assert "uid=1000" in _value_after(node_args, "--tmpfs")
    assert "--read-only" in node_args
    assert _value_after(node_args, "--network") == "none"
    assert "apparmor=docker-sandbox" in node_args
    assert "seccomp=/etc/docker/seccomp-profile.json" in node_args


def test_docker_run_args_never_shell_interpret_the_command(monkeypatch, tmp_path):
    command = "console.log(1); `rm -rf /`; $(id) --privileged"
    _, _, args = _run_args(monkeypatch, tmp_path, runtime="node", command=command)
    assert args[-2:] == ["-e", command]
    assert args.count("--entrypoint") == 1
    assert "--privileged" not in args


def test_docker_run_args_reject_unsupported_runtime(monkeypatch, tmp_path):
    with pytest.raises(ValueError):
        _run_args(monkeypatch, tmp_path, runtime="ruby")


def test_docker_run_args_reject_missing_workspace(monkeypatch, tmp_path):
    _set_settings(monkeypatch, sandbox_seccomp_profile="x", sandbox_apparmor_profile="y")
    with pytest.raises(ValueError):
        _build_docker_run_args(_sandbox(), tmp_path / "does-not-exist")


def test_docker_run_args_require_profiles(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _set_settings(monkeypatch, sandbox_seccomp_profile="", sandbox_apparmor_profile="y")
    with pytest.raises(ValueError):
        _build_docker_run_args(_sandbox(), workspace)

    _set_settings(monkeypatch, sandbox_seccomp_profile="y", sandbox_apparmor_profile="")
    with pytest.raises(ValueError):
        _build_docker_run_args(_sandbox(), workspace)


def test_environment_variable_names_cannot_inject_options(monkeypatch, tmp_path):
    _, _, args = _run_args(
        monkeypatch,
        tmp_path,
        environment={
            "SAFE_KEY": "value",
            "lower_key": "lower",
            "1BAD": "rejected",
            "--privileged": "rejected",
            "lower-case": "rejected",
        },
    )
    env_pairs = [args[i + 1] for i, a in enumerate(args) if a == "-e"]
    assert "SAFE_KEY=value" in env_pairs
    assert "LOWER_KEY=lower" in env_pairs
    assert all("1BAD" not in pair for pair in env_pairs)
    assert all("PRIVILEGED" not in pair for pair in env_pairs)
    assert all("LOWER-CASE" not in pair for pair in env_pairs)
    assert "--privileged" not in args
    # One -e flag per accepted variable, always as a separate argv item.
    assert len(env_pairs) == 2


def test_docker_args_redaction_removes_secret_values():
    args = [
        "docker", "run",
        "-e", "SECRET=super-secret-value",
        "--env=TOKEN=api-token-value",
        "--env", "PASSWORD=password-value",
        "image",
    ]
    redacted = _redact_docker_args(args)
    joined = " ".join(redacted)
    for secret in ("super-secret-value", "api-token-value", "password-value"):
        assert secret not in joined
    assert "SECRET=<redacted>" in redacted
    assert "--env=TOKEN=<redacted>" in redacted
    assert "PASSWORD=<redacted>" in redacted
    assert redacted[-1] == "image"


# ---------------------------------------------------------------------------
# workspace handling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_workspace_is_private_and_rejects_escapes(monkeypatch, tmp_path):
    root = tmp_path / "sandbox-root"
    _set_settings(monkeypatch, sandbox_workspace_root=str(root))
    sandbox = _sandbox(
        files={
            "ok.txt": "ok",
            "nested/file.txt": "nested",
            "../escape.txt": "escape",
            "/absolute.txt": "absolute",
            "bad\x00name": "nul",
            "not-a-string": 42,
        }
    )

    workspace = await _prepare_sandbox_workspace(sandbox)
    try:
        assert workspace.parent == root
        assert stat.S_IMODE(workspace.stat().st_mode) == 0o700
        assert (workspace / "ok.txt").read_text() == "ok"
        assert stat.S_IMODE((workspace / "ok.txt").stat().st_mode) == 0o600
        assert (workspace / "nested/file.txt").read_text() == "nested"
        assert not (tmp_path / "escape.txt").exists()
        assert not (workspace / "escape.txt").exists()
        assert not (workspace / "absolute.txt").exists()
        assert not (workspace / "not-a-string").exists()
    finally:
        import shutil

        shutil.rmtree(workspace, ignore_errors=True)


@pytest.mark.asyncio
async def test_workspace_root_must_be_absolute(monkeypatch):
    _set_settings(monkeypatch, sandbox_workspace_root="relative/path")
    with pytest.raises(ValueError, match="absolute"):
        await _prepare_sandbox_workspace(_sandbox())


@pytest.mark.asyncio
async def test_workspace_root_failure_is_reported(monkeypatch, tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("file")
    _set_settings(monkeypatch, sandbox_workspace_root=str(blocker / "child"))
    with pytest.raises(ValueError, match="not writable"):
        await _prepare_sandbox_workspace(_sandbox())


# ---------------------------------------------------------------------------
# fail-closed runtime behaviour
# ---------------------------------------------------------------------------


class _FakeProcess:
    def __init__(self, *, communicate_exc: BaseException | None = None):
        self.returncode = None
        self.killed = False
        self.communicate_exc = communicate_exc

    async def communicate(self):
        if self.communicate_exc is not None:
            raise self.communicate_exc
        await asyncio.sleep(30)
        return b"", b""

    def kill(self):
        self.killed = True

    async def wait(self):
        self.returncode = -9
        return self.returncode


@pytest.mark.asyncio
async def test_missing_seccomp_profile_fails_closed_without_invoking_docker(
    monkeypatch, tmp_path
):
    _set_settings(
        monkeypatch,
        sandbox_seccomp_profile=str(tmp_path / "missing-seccomp.json"),
        sandbox_apparmor_profile="docker-sandbox",
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "submitted.txt").write_text("data")

    invoked = False

    async def _forbidden(*args, **kwargs):
        nonlocal invoked
        invoked = True
        raise AssertionError("docker must not be invoked without a seccomp profile")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _forbidden)

    exit_code, stdout, stderr = await _run_sandbox_in_container(
        _sandbox(), workspace
    )

    assert (exit_code, stdout) == (-1, "")
    assert "seccomp profile not found" in stderr
    assert invoked is False
    # Fail-closed path must still delete submitted files.
    assert not workspace.exists()


@pytest.mark.asyncio
async def test_timeout_kills_and_removes_the_container(monkeypatch, tmp_path):
    seccomp = tmp_path / "seccomp.json"
    seccomp.write_text("{}")
    _set_settings(
        monkeypatch,
        sandbox_seccomp_profile=str(seccomp),
        sandbox_apparmor_profile="docker-sandbox",
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "submitted.txt").write_text("data")

    process = _FakeProcess()
    removed: list[str] = []

    async def _create(*args, **kwargs):
        assert args[0] == "docker"
        return process

    async def _remove(name: str):
        removed.append(name)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _create)
    monkeypatch.setattr(tasks, "_remove_sandbox_container", _remove)

    with pytest.raises(tasks.SandboxExecutionTimeout, match="timed out after 0.01 seconds"):
        await _run_sandbox_in_container(
            _sandbox(timeout_seconds=0.01), workspace
        )

    assert process.killed is True
    assert len(removed) == 1 and removed[0].startswith("ai-agent-sandbox-7-")
    assert not workspace.exists()


@pytest.mark.asyncio
async def test_cancellation_kills_and_removes_the_container(monkeypatch, tmp_path):
    seccomp = tmp_path / "seccomp.json"
    seccomp.write_text("{}")
    _set_settings(
        monkeypatch,
        sandbox_seccomp_profile=str(seccomp),
        sandbox_apparmor_profile="docker-sandbox",
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    process = _FakeProcess(communicate_exc=asyncio.CancelledError())
    removed: list[str] = []

    async def _create(*args, **kwargs):
        return process

    async def _remove(name: str):
        removed.append(name)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _create)
    monkeypatch.setattr(tasks, "_remove_sandbox_container", _remove)

    with pytest.raises(asyncio.CancelledError):
        await _run_sandbox_in_container(_sandbox(), workspace)

    assert process.killed is True
    assert len(removed) == 1
    assert not workspace.exists()


# ---------------------------------------------------------------------------
# container cleanup helper
# ---------------------------------------------------------------------------


class _FakeCli:
    """A docker CLI subprocess stand-in. ``hang`` blocks until killed."""

    def __init__(self, *, returncode: int = 0, stderr: bytes = b"", hang: bool = False):
        self._final_returncode = returncode
        self._stderr = stderr
        self._hang = hang
        self._killed = asyncio.Event()
        self.returncode: int | None = None
        self.killed = False
        self.reaped = False

    async def communicate(self):
        if self._hang:
            await self._killed.wait()
        self.returncode = self._final_returncode
        return None, self._stderr

    def kill(self):
        self.killed = True
        self._killed.set()

    async def wait(self):
        if self._hang:
            await self._killed.wait()
            self.returncode = -9
        else:
            self.returncode = self._final_returncode
        self.reaped = True
        return self.returncode


def _fake_docker(monkeypatch, *, rm, inspect=None):
    """Route `docker rm` / `docker container inspect` to fake processes."""
    calls: list[tuple[str, ...]] = []

    async def _create(*args, **kwargs):
        calls.append(args)
        target = rm if args[1] == "rm" else inspect
        if isinstance(target, BaseException):
            raise target
        assert target is not None, f"unexpected docker call: {args}"
        return target

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _create)
    return calls


def _cleanup_records(caplog, event: str = "sandbox_container_cleanup_failed"):
    return [r for r in caplog.records if r.getMessage() == event]


async def test_cleanup_success_is_silent_and_does_not_probe(monkeypatch, caplog):
    calls = _fake_docker(monkeypatch, rm=_FakeCli(returncode=0))
    with caplog.at_level("INFO"):
        await tasks._remove_sandbox_container("ai-agent-sandbox-7-abc")

    assert calls == [("docker", "rm", "--force", "ai-agent-sandbox-7-abc")]
    assert not _cleanup_records(caplog)


def test_cleanup_timeout_exceeds_dockers_ten_second_fallback():
    assert tasks.SANDBOX_CLEANUP_TIMEOUT_SECONDS >= 20


async def test_slow_cleanup_cli_is_killed_and_reaped_on_timeout(monkeypatch, caplog):
    monkeypatch.setattr(tasks, "SANDBOX_CLEANUP_TIMEOUT_SECONDS", 0.01)
    rm = _FakeCli(hang=True)
    _fake_docker(monkeypatch, rm=rm, inspect=_FakeCli(returncode=0))

    with caplog.at_level("INFO"):
        await tasks._remove_sandbox_container("ai-agent-sandbox-7-abc")

    assert rm.killed is True
    assert rm.reaped is True and rm.returncode == -9
    (record,) = _cleanup_records(caplog)
    assert record.error_type == "TimeoutError"
    assert record.error  # never an empty message
    assert record.container_state == "present"
    assert record.container_name == "ai-agent-sandbox-7-abc"


async def test_cleanup_timeout_with_container_already_gone_is_not_a_failure(
    monkeypatch, caplog
):
    monkeypatch.setattr(tasks, "SANDBOX_CLEANUP_TIMEOUT_SECONDS", 0.01)
    rm = _FakeCli(hang=True)
    gone = _FakeCli(returncode=1, stderr=b"Error response from daemon: No such container: x")
    _fake_docker(monkeypatch, rm=rm, inspect=gone)

    with caplog.at_level("INFO"):
        await tasks._remove_sandbox_container("ai-agent-sandbox-7-abc")

    assert rm.reaped is True
    assert not _cleanup_records(caplog)
    assert _cleanup_records(caplog, "sandbox_container_already_removed")


async def test_already_removed_container_does_not_log_a_failure(monkeypatch, caplog):
    missing = b"Error response from daemon: No such container: ai-agent-sandbox-7-abc"
    _fake_docker(
        monkeypatch,
        rm=_FakeCli(returncode=1, stderr=missing),
        inspect=_FakeCli(returncode=1, stderr=missing),
    )

    with caplog.at_level("INFO"):
        await tasks._remove_sandbox_container("ai-agent-sandbox-7-abc")

    assert not _cleanup_records(caplog)
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]


async def test_cleanup_failure_logs_exit_code_and_stderr(monkeypatch, caplog):
    _fake_docker(
        monkeypatch,
        rm=_FakeCli(returncode=1, stderr=b"Error response from daemon: permission denied"),
        inspect=_FakeCli(returncode=0),
    )

    with caplog.at_level("INFO"):
        await tasks._remove_sandbox_container("ai-agent-sandbox-7-abc")

    (record,) = _cleanup_records(caplog)
    assert record.error_type == "DockerRemoveFailed"
    assert record.exit_code == 1
    assert "permission denied" in record.error
    assert record.container_state == "present"


async def test_cleanup_failure_logs_exception_type_and_unknown_state(monkeypatch, caplog):
    # The probe fails the same way, so the container state is unknown and the
    # failure must still be reported.
    _fake_docker(monkeypatch, rm=FileNotFoundError("docker"), inspect=OSError())

    with caplog.at_level("INFO"):
        await tasks._remove_sandbox_container("ai-agent-sandbox-7-abc")

    (record,) = _cleanup_records(caplog)
    assert record.error_type == "FileNotFoundError"
    assert record.error
    assert record.container_state == "unknown"


async def test_cleanup_cancellation_reaps_the_cli_and_propagates(monkeypatch):
    rm = _FakeCli(hang=True)
    _fake_docker(monkeypatch, rm=rm)

    task = asyncio.create_task(tasks._remove_sandbox_container("ai-agent-sandbox-7-abc"))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert rm.killed is True and rm.reaped is True


# ---------------------------------------------------------------------------
# Compose wiring
# ---------------------------------------------------------------------------


def _compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def test_socket_proxy_is_pinned_and_minimal():
    services = _compose()["services"]
    proxy = services["docker-socket-proxy"]

    assert proxy["image"] == "tecnativa/docker-socket-proxy:v0.5.0"
    env = proxy["environment"]
    # `docker run` needs these sections, but nothing else.
    assert env["CONTAINERS"] == 1
    assert env["IMAGES"] == 1
    assert env["POST"] == 1
    assert env["EXEC"] == 0
    for name in (
        "ALLOW_RESTARTS",
        "ALLOW_PAUSE",
        "ALLOW_UNPAUSE",
        "AUTH",
        "BUILD",
        "COMMIT",
        "CONFIGS",
        "DISTRIBUTION",
        "GRPC",
        "NETWORKS",
        "NODES",
        "PLUGINS",
        "SECRETS",
        "SERVICES",
        "SESSION",
        "SWARM",
        "SYSTEM",
        "TASKS",
        "VOLUMES",
    ):
        assert env[name] == 0, f"{name} must be disabled"

    assert proxy["networks"] == ["sandbox_control"]
    assert proxy["read_only"] is True
    assert "ALL" in proxy["cap_drop"]
    assert "no-new-privileges:true" in proxy["security_opt"]
    assert proxy["volumes"] == ["/var/run/docker.sock:/var/run/docker.sock:ro"]


def test_sandbox_control_network_is_internal():
    networks = _compose()["networks"]
    assert networks["sandbox_control"]["internal"] is True


def test_only_sandbox_worker_can_reach_the_socket_proxy():
    services = _compose()["services"]
    for name, service in services.items():
        networks = service.get("networks") or []
        if name in ("sandbox-worker", "docker-socket-proxy"):
            assert "sandbox_control" in networks
        else:
            assert "sandbox_control" not in networks, (
                f"{name} must not join the Docker socket network"
            )


def test_sandbox_worker_mounts_the_same_absolute_workspace_path():
    service = _compose()["services"]["sandbox-worker"]
    env = service["environment"]
    assert env["SANDBOX_WORKSPACE_ROOT"] == (
        "${SANDBOX_WORKSPACE_ROOT:-/var/lib/ai-agent-sandbox/workspaces}"
    )
    assert env["SANDBOX_SECCOMP_PROFILE"] == (
        "${SANDBOX_SECCOMP_PROFILE:-/etc/docker/seccomp-profile.json}"
    )
    assert env["SANDBOX_APPARMOR_PROFILE"] == (
        "${SANDBOX_APPARMOR_PROFILE:-docker-sandbox}"
    )

    assert len(service["volumes"]) == 1
    volume = service["volumes"][0]
    match = re.fullmatch(
        r"\$\{SANDBOX_WORKSPACE_ROOT:-([^}]+)\}:"
        r"\$\{SANDBOX_WORKSPACE_ROOT:-([^}]+)\}",
        volume,
    )
    assert match, f"unexpected workspace volume mapping: {volume}"
    assert match.group(1) == match.group(2), (
        "host and container workspace paths must be identical"
    )

    assert "default" in service["networks"]
    assert "sandbox_control" in service["networks"]
    assert "docker-socket-proxy" in service["depends_on"]
    assert "ALL" in service["cap_drop"]
    assert "no-new-privileges:true" in service["security_opt"]
    # The old tmpfs /workspace masked the host bind mount and hid files
    # from the Docker daemon; only /tmp should be tmpfs now.
    tmpfs = service.get("tmpfs") or []
    assert all(not entry.startswith("/workspace") for entry in tmpfs)
    assert any(entry.startswith("/tmp") for entry in tmpfs)


def test_compose_requires_explicit_environment_and_trusted_hosts():
    services = _compose()["services"]
    for name in ("api", "worker", "beat", "sandbox-worker"):
        env = services[name]["environment"]
        assert env["ENVIRONMENT"] == "${ENVIRONMENT:?ENVIRONMENT is required}", (
            f"{name} must not silently default to development"
        )
        assert "TRUSTED_HOSTS" in env
        assert "PROXY_TRUSTED_IPS" in env


def test_compose_propagates_outbox_and_rate_limit_settings():
    services = _compose()["services"]
    for name in ("api", "worker", "beat"):
        env = services[name]["environment"]
        assert "OUTBOX_POLL_INTERVAL_SECONDS" in env
        assert "OUTBOX_BATCH_SIZE" in env
    for name in ("api", "worker", "beat", "sandbox-worker"):
        env = services[name]["environment"]
        assert "RATE_LIMIT_WORKSPACE_CREATE_PER_MINUTE" in env
        assert "RATE_LIMIT_PROJECT_CREATE_PER_MINUTE" in env


def test_compose_rate_limit_defaults_match_application_config():
    """Every RATE_LIMIT_* env var in docker-compose.yml must have a
    ``:-`` fallback default matching the application default in
    app/core/config.py, so unset variables never resolve to empty
    strings that Pydantic cannot parse as int."""
    services = _compose()["services"]
    expected = {
        "RATE_LIMIT_LOGIN_PER_MINUTE": "5",
        "RATE_LIMIT_CHAT_PER_MINUTE": "20",
        "RATE_LIMIT_CONVERSATION_CREATE_PER_MINUTE": "30",
        "RATE_LIMIT_WORKSPACE_CREATE_PER_MINUTE": "10",
        "RATE_LIMIT_PROJECT_CREATE_PER_MINUTE": "20",
        "RATE_LIMIT_SANDBOX_CREATE_PER_MINUTE": "10",
    }
    for name in ("api", "worker", "beat", "sandbox-worker"):
        env = services[name]["environment"]
        for var, default in expected.items():
            assert var in env, f"{name} missing {var}"
            value = env[var]
            assert value == f"${{{var}:-{default}}}", (
                f"{name}.{var} must use ':-{default}' fallback, got {value!r}"
            )


def test_compose_hardens_every_application_container():
    services = _compose()["services"]
    for name in ("migrate", "api", "worker", "beat", "sandbox-worker"):
        service = services[name]
        assert service["read_only"] is True, f"{name} root filesystem must be read-only"
        assert "ALL" in service["cap_drop"], f"{name} must drop all capabilities"
        assert "no-new-privileges:true" in service["security_opt"]
        assert any(entry.startswith("/tmp") for entry in service["tmpfs"]), (
            f"{name} needs a writable tmpfs for temporary files"
        )


def test_env_example_documents_required_production_settings():
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for key in (
        "ENVIRONMENT=",
        "TRUSTED_HOSTS=",
        "PROXY_TRUSTED_IPS=",
        "RATE_LIMIT_WORKSPACE_CREATE_PER_MINUTE=",
        "RATE_LIMIT_PROJECT_CREATE_PER_MINUTE=",
        "RATE_LIMIT_SANDBOX_CREATE_PER_MINUTE=",
        "SANDBOX_WORKSPACE_ROOT=",
        "SANDBOX_SECCOMP_PROFILE=",
        "SANDBOX_APPARMOR_PROFILE=",
    ):
        assert key in text, f".env.example is missing {key}"
    # Optional settings should still be documented.
    assert "OUTBOX_POLL_INTERVAL_SECONDS" in text
    assert "OUTBOX_BATCH_SIZE" in text


# ---------------------------------------------------------------------------
# request schema validation
# ---------------------------------------------------------------------------


def _request(**overrides) -> dict:
    values = {
        "runtime": "python",
        "command": "print(1)",
        "files": {"main.py": "print(1)"},
        "environment": {"SAFE": "value"},
    }
    values.update(overrides)
    return values


def test_sandbox_request_accepts_normal_payload():
    request = SandboxCreateRequest(**_request())
    assert request.files == {"main.py": "print(1)"}
    assert request.environment == {"SAFE": "value"}


@pytest.mark.parametrize(
    "path",
    ["/etc/passwd", "../escape", "a/../escape", "a//b", "", "bad\x00name"],
)
def test_sandbox_request_rejects_escaping_paths(path):
    with pytest.raises(ValidationError):
        SandboxCreateRequest(**_request(files={path: "x"}))


def test_sandbox_request_rejects_too_many_files():
    with pytest.raises(ValidationError):
        SandboxCreateRequest(
            **_request(files={f"file-{i}.txt": "x" for i in range(101)})
        )


@pytest.mark.parametrize("key", ["1BAD", "bad-key", "bad key", "", "--privileged"])
def test_sandbox_request_rejects_invalid_environment_names(key):
    with pytest.raises(ValidationError):
        SandboxCreateRequest(**_request(environment={key: "x"}))


def test_sandbox_request_rejects_too_many_environment_variables():
    with pytest.raises(ValidationError):
        SandboxCreateRequest(
            **_request(environment={f"VAR_{i}": "x" for i in range(51)})
        )


def test_sandbox_request_rejects_oversized_environment_value():
    with pytest.raises(ValidationError):
        SandboxCreateRequest(**_request(environment={"SAFE": "x" * 4097}))


def test_sandbox_request_rejects_non_string_file_content():
    with pytest.raises(ValidationError):
        SandboxCreateRequest(**_request(files={"main.py": 123}))


def test_sandbox_request_rejects_non_string_environment_value():
    with pytest.raises(ValidationError):
        SandboxCreateRequest(**_request(environment={"SAFE": 123}))


def test_containers_are_labelled_with_the_deployment_instance(monkeypatch, tmp_path):
    _set_settings(monkeypatch, sandbox_instance_id="prod-eu1")
    _, _, args = _run_args(monkeypatch, tmp_path)
    assert _value_after(args, "--label") == "ai-agent.sandbox.instance=prod-eu1"
    assert args.index("--label") < args.index("--entrypoint")  # an option, not a command argument


def test_instance_id_is_validated():
    import pydantic
    from app.core.config import Settings
    with pytest.raises(pydantic.ValidationError):
        Settings(sandbox_instance_id="Bad Value; rm -rf")

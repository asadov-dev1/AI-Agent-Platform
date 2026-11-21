"""Worker-side pieces of the browser runtime.

The browser runs through the platform's existing sandbox pipeline (one
``sandboxes`` row per action, the same queue/outbox, deadline, user
termination and orphan reaping), with its own container profile: network
access ONLY through the operator-configured egress network, a filtering
proxy inside the container (app/browser/driver.py), non-root, all
capabilities dropped, read-only root filesystem, no-new-privileges.

Limitation (CLAUDE.md Sec. 17): Docker's default AppArmor/seccomp profiles
apply unless the operator installs a dedicated one; Chromium runs with
--no-sandbox because the default seccomp profile forbids its user-namespace
sandbox. Runtime confinement of this container has NOT been verified.
"""
import json
from pathlib import Path
from uuid import uuid4

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.sandbox_runtime import (
    SANDBOX_GID, SANDBOX_INSTANCE_LABEL, SANDBOX_NOFILE_LIMIT, SANDBOX_STOP_TIMEOUT_SECONDS, SANDBOX_UID,
)

logger = get_logger(__name__)
BROWSER_RUNTIME = "browser"
DRIVER_COMMAND = "import runpy; runpy.run_path('/workspace/src/driver.py', run_name='__main__')"
_BROWSER_DIR = Path(__file__).resolve().parent.parent / "browser"
BROWSER_MAX_OUTPUT_BYTES = 4 * 1024 * 1024


async def prepare_browser_workspace(sandbox, workspace: Path) -> None:
    """Adds the driver, the policy module and the session's decrypted storage
    state to the workspace. Fails closed (raises) unless the sandbox's user
    owns the session named in its request."""
    from app.code.crypto import TokenCryptoError, decrypt_token
    from app.database.session import new_worker_session_context
    from app.repositories.browser_repository import BrowserRepository

    request = json.loads(sandbox.files.get("request.json", "{}"))
    session_id = request.get("session_id")
    if not isinstance(session_id, int):
        raise ValueError("browser request has no session")
    for name in ("driver.py", "policy.py"):
        target = workspace / name
        target.write_text((_BROWSER_DIR / name).read_text(encoding="utf-8"), encoding="utf-8")
        target.chmod(0o444)
    async with new_worker_session_context() as session:
        row = await BrowserRepository(session).get_session(session_id, sandbox.user_id, with_state=True)
        if row is None or row.status != "active":
            raise ValueError("browser session is not available to this sandbox")
        if row.storage_state_enc:
            try:
                state = decrypt_token(get_settings(), row.storage_state_enc)
            except TokenCryptoError as exc:
                raise ValueError("browser session state cannot be decrypted") from exc
            target = workspace / "state.json"
            target.write_text(state, encoding="utf-8")
            target.chmod(0o400)
    # The container user (same uid) reads everything; nobody else can: the
    # workspace is private to the worker and removed after the run.
    for child in workspace.iterdir():
        child.chmod(0o400)


def build_browser_docker_args(sandbox, workspace: Path, container_name: str | None = None) -> list[str]:
    settings = get_settings()
    if not settings.browser_enabled or not settings.browser_network:
        raise ValueError("browser automation is not enabled (BROWSER_ENABLED / BROWSER_NETWORK)")
    workspace = workspace.resolve()
    if not workspace.is_dir() or any(ch in str(workspace) for ch in (",", "\n", "\r", "\x00")):
        raise ValueError("browser workspace is missing or has an unsupported path")
    name = container_name or f"ai-agent-browser-{sandbox.id}-{uuid4().hex[:12]}"
    memory = f"{sandbox.memory_limit_mb or settings.browser_memory_mb}m"
    args = [
        "docker", "run", "--rm", "--name", name,
        "--label", f"{SANDBOX_INSTANCE_LABEL}={settings.sandbox_instance_id}", "--init",
        "--entrypoint", settings.browser_python_path,
        "--user", f"{SANDBOX_UID}:{SANDBOX_GID}",
        "--workdir", "/workspace/src",
        "--memory", memory, "--memory-swap", memory,
        "--cpus", str(sandbox.cpu_limit or settings.browser_cpus),
        "--pids-limit", "512",
        "--shm-size", "256m",
        "--read-only",
        "--tmpfs", f"/tmp:rw,nosuid,nodev,size=512m,uid={SANDBOX_UID},gid={SANDBOX_GID},mode=0700",
        "--env", "HOME=/tmp",
        "--security-opt", "no-new-privileges:true",
        "--security-opt", f"apparmor={settings.browser_apparmor_profile}",
        "--cap-drop", "ALL",
        "--network", settings.browser_network,
        "--ulimit", "core=0:0", "--ulimit", f"nofile={SANDBOX_NOFILE_LIMIT}:{SANDBOX_NOFILE_LIMIT}",
        "--stop-timeout", str(SANDBOX_STOP_TIMEOUT_SECONDS),
        "--log-driver", "none",
        "--mount", f"type=bind,source={workspace},target=/workspace/src,readonly=true",
    ]
    if settings.browser_seccomp_profile:
        args += ["--security-opt", f"seccomp={settings.browser_seccomp_profile}"]
    args += [settings.browser_image, "-c", DRIVER_COMMAND]
    return args

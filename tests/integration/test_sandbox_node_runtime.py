"""Real-container tests for the Node.js sandbox runtime.

Unlike ``tests/unit/test_sandbox_hardening.py`` these launch an actual
``node:20-slim`` container through the production code path
(``_prepare_sandbox_workspace`` -> ``_run_sandbox_in_container``), with the
repository seccomp profile and the host's loaded ``docker-sandbox`` AppArmor
profile. Nothing is mocked.

They are read-only with respect to the host: no image is pulled, no AppArmor
profile is loaded or reloaded, and only containers created by the test are
started (``--rm``). When a prerequisite is missing the module is skipped
with the reason, never silently passed.
"""
import asyncio
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.domain.sandbox.models import Sandbox
from app.core.sandbox_runtime import SANDBOX_GID, SANDBOX_RUNTIMES, SANDBOX_UID
from app.workers.tasks import (
    _prepare_sandbox_workspace,
    SandboxExecutionTimeout,
    _run_sandbox_in_container,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SECCOMP = REPO_ROOT / "app" / "sandbox" / "seccomp-profile.json"
NODE_IMAGE = SANDBOX_RUNTIMES["node"].image
NODE_BIN = SANDBOX_RUNTIMES["node"].interpreter


def _docker(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout
    )


def _skip_reason() -> str | None:
    if shutil.which("docker") is None:
        return "docker CLI not available"
    if os.environ.get("DOCKER_HOST"):
        # The workspace is bind-mounted by path, so the daemon must share
        # this filesystem.
        return "DOCKER_HOST is set; a local Docker daemon is required"
    if os.getuid() != SANDBOX_UID:
        return f"workspace files are 0600, so tests must run as uid {SANDBOX_UID}"
    try:
        if _docker("image", "inspect", NODE_IMAGE).returncode != 0:
            return f"{NODE_IMAGE} is not present locally (tests do not pull)"
        profile = get_settings().sandbox_apparmor_profile
        probe = _docker(
            "run", "--rm", "--network", "none",
            "--security-opt", f"apparmor={profile}",
            "--entrypoint", NODE_BIN, NODE_IMAGE, "-e", "0",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker daemon not usable: {exc}"
    if probe.returncode != 0:
        return (
            f"AppArmor profile {profile!r} is not usable on this host: "
            f"{probe.stderr.strip()[-200:]}"
        )
    return None


_REASON = _skip_reason()
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(_REASON is not None, reason=_REASON or ""),
]


async def _run_node(monkeypatch, tmp_path, command: str, **overrides):
    settings = get_settings()
    monkeypatch.setattr(settings, "sandbox_workspace_root", str(tmp_path / "root"))
    monkeypatch.setattr(settings, "sandbox_seccomp_profile", str(SECCOMP))
    values = {
        "id": 4242,
        "project_id": 1,
        "user_id": 1,
        "status": "queued",
        "runtime": "node",
        "command": command,
        "files": {},
        "environment": {},
        "cpu_limit": 1.0,
        "memory_limit_mb": 128,
        "timeout_seconds": 30,
        "max_output_bytes": 64 * 1024,
    }
    values.update(overrides)
    sandbox = Sandbox(**values)
    workspace = await _prepare_sandbox_workspace(sandbox)
    result = await _run_sandbox_in_container(sandbox, workspace)
    # The launcher owns workspace cleanup.
    assert not workspace.exists()
    return result


async def test_node_executes_as_the_unprivileged_sandbox_user(monkeypatch, tmp_path):
    code, out, err = await _run_node(
        monkeypatch,
        tmp_path,
        "console.log([process.version.split('.')[0], process.getuid(),"
        " process.getgid(), process.env.GREETING].join(' '));"
        "setTimeout(() => Promise.resolve().then(() => console.log('async ok')), 5)",
        environment={"GREETING": "hi"},
    )
    assert (code, err) == (0, "")
    assert out.splitlines() == [f"v20 {SANDBOX_UID} {SANDBOX_GID} hi", "async ok"]


async def test_node_exit_code_and_stderr_are_reported(monkeypatch, tmp_path):
    code, out, err = await _run_node(
        monkeypatch, tmp_path, "console.error('boom'); process.exit(3)"
    )
    assert (code, out, err.strip()) == (3, "", "boom")


async def test_node_reads_submitted_files_but_cannot_modify_them(monkeypatch, tmp_path):
    code, out, err = await _run_node(
        monkeypatch,
        tmp_path,
        "const fs = require('fs');"
        "console.log(process.cwd());"
        "console.log(require('./lib/answer.js'));"
        "console.log(fs.readFileSync('data.txt', 'utf8'));"
        "for (const p of ['data.txt', 'new.txt']) {"
        "  try { fs.writeFileSync(p, 'x'); console.log('WROTE ' + p); }"
        "  catch (e) { console.log(p + ' ' + e.code); } }",
        files={"data.txt": "payload", "lib/answer.js": "module.exports = 42;"},
    )
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "/workspace/src",
        "42",
        "payload",
        "data.txt EROFS",
        "new.txt EROFS",
    ]


async def test_node_tmp_scratch_is_writable_by_uid_1000(monkeypatch, tmp_path):
    code, out, err = await _run_node(
        monkeypatch,
        tmp_path,
        "const fs = require('fs'), os = require('os');"
        "const st = fs.statSync('/tmp');"
        "console.log([os.tmpdir(), st.uid, st.gid, (st.mode & 0o777).toString(8)].join(' '));"
        "fs.writeFileSync('/tmp/a.txt', 'scratch');"
        "fs.appendFileSync('/tmp/a.txt', '!');"
        "console.log(fs.readFileSync('/tmp/a.txt', 'utf8'), fs.statSync('/tmp/a.txt').uid);"
        "fs.mkdirSync('/tmp/d/e', { recursive: true });"
        "fs.writeFileSync('/tmp/d/e/b.json', JSON.stringify({ ok: true }));"
        "console.log(fs.readdirSync('/tmp/d/e').join(), require('/tmp/d/e/b.json').ok);"
        "fs.renameSync('/tmp/a.txt', '/tmp/d/c.txt'); fs.unlinkSync('/tmp/d/c.txt');"
        "console.log(fs.existsSync('/tmp/d/c.txt'));",
    )
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        f"/tmp {SANDBOX_UID} {SANDBOX_GID} 700",
        f"scratch! {SANDBOX_UID}",
        "b.json true",
        "false",
    ]


async def test_node_scratch_is_size_limited(monkeypatch, tmp_path):
    # max_output_bytes=64KiB -> the tmpfs floor of 1 MiB applies.
    code, out, err = await _run_node(
        monkeypatch,
        tmp_path,
        "try { require('fs').writeFileSync('/tmp/big', Buffer.alloc(8 * 1024 * 1024));"
        " console.log('WROTE'); } catch (e) { console.log(e.code); }",
    )
    assert (code, out.strip(), err) == (0, "ENOSPC", "")


async def test_node_stays_confined(monkeypatch, tmp_path):
    """Read-only rootfs, AppArmor, seccomp, no caps and no network all hold."""
    code, out, err = await _run_node(
        monkeypatch,
        tmp_path,
        "const fs = require('fs'), cp = require('child_process');"
        "const attempt = (label, fn) => {"
        "  try { fn(); console.log(label + ' ALLOWED'); }"
        "  catch (e) { console.log(label + ' ' + (e.code || 'ERR')); } };"
        "attempt('rootfs', () => fs.writeFileSync('/home/node/x', '1'));"
        "attempt('etc', () => fs.writeFileSync('/etc/x', '1'));"
        "attempt('sys', () => fs.readdirSync('/sys'));"
        "attempt('procsys', () => fs.readFileSync('/proc/sys/kernel/hostname'));"
        "attempt('shell', () => cp.execFileSync('/bin/sh', ['-c', 'id']));"
        "fs.writeFileSync('/tmp/x.sh', '#!/bin/sh\\necho hi\\n'); fs.chmodSync('/tmp/x.sh', 0o755);"
        "attempt('tmpexec', () => cp.execFileSync('/tmp/x.sh'));"
        "attempt('netifs', () => require('os').networkInterfaces());"
        "const s = require('net').connect(80, '1.1.1.1');"
        "s.on('error', (e) => {"
        "  console.log('connect ' + e.code);"
        "  const status = fs.readFileSync('/proc/self/status', 'utf8');"
        "  for (const k of ['CapEff', 'NoNewPrivs', 'Seccomp'])"
        "    console.log(k + ' ' + status.match(new RegExp(k + ':\\\\s*(\\\\S+)'))[1]);"
        "});",
    )
    assert err == ""
    assert code == 0
    lines = out.splitlines()
    assert lines[:6] == [
        "rootfs EROFS",
        "etc EROFS",
        "sys EACCES",
        "procsys EACCES",
        "shell EACCES",
        "tmpexec EACCES",
    ]
    # socket() is not on the seccomp allowlist, so there is no network API
    # at all -- independent of --network none and the AppArmor deny.
    assert lines[6] == "netifs ERR_SYSTEM_ERROR"
    assert lines[7] in ("connect EACCES", "connect EPERM")
    assert lines[8:] == ["CapEff 0000000000000000", "NoNewPrivs 1", "Seccomp 2"]


async def test_node_timeout_is_enforced_and_container_removed(monkeypatch, tmp_path):
    with pytest.raises(SandboxExecutionTimeout, match="timed out after 3 seconds"):
        await _run_node(
            monkeypatch, tmp_path, "setInterval(() => {}, 1000)", timeout_seconds=3
        )
    # The launcher owns workspace cleanup on the timeout path as well.
    assert not any((tmp_path / "root").iterdir())
    # `docker rm --force` returns once the kill is issued; the daemon's
    # --rm teardown of the container record completes shortly afterwards.
    deadline = time.monotonic() + 15
    while True:
        leftover = _docker(
            "ps", "-a", "--filter", "name=ai-agent-sandbox-4242-",
            "--format", "{{.Names}} {{.Status}}",
        ).stdout.strip()
        if not leftover or time.monotonic() > deadline:
            break
        await asyncio.sleep(0.25)
    assert leftover == ""

"""The sandbox runtime configuration has exactly one definition.

``app.core.sandbox_runtime`` owns images, interpreter paths and fixed
execution limits. These tests pin that contract and guard against the
definitions drifting back into the worker module or out of sync with the
runtime enum, the request schema and the AppArmor profile.
"""

import dataclasses
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core import sandbox_runtime
from app.core.sandbox_runtime import (
    SANDBOX_RUNTIMES,
    SandboxRuntimeConfig,
    get_sandbox_runtime,
)
from app.domain.sandbox.models import SandboxRuntime
from app.schemas.sandbox import SandboxCreateRequest
from app.workers import tasks

REPO_ROOT = Path(__file__).resolve().parents[2]
APPARMOR_PROFILE = REPO_ROOT / "app" / "sandbox" / "apparmor-profile"
TASKS_SOURCE = REPO_ROOT / "app" / "workers" / "tasks.py"


def test_runtime_definitions_are_pinned():
    assert dict(SANDBOX_RUNTIMES) == {
        "python": SandboxRuntimeConfig("python:3.12-slim", "/usr/local/bin/python3", "-c"),
        "node": SandboxRuntimeConfig("node:20-slim", "/usr/local/bin/node", "-e"),
    }


def test_fixed_execution_settings_are_pinned():
    assert sandbox_runtime.SANDBOX_SRC_MOUNT == "/workspace/src"
    assert sandbox_runtime.SANDBOX_SCRATCH_DIR == "/tmp"
    assert (sandbox_runtime.SANDBOX_UID, sandbox_runtime.SANDBOX_GID) == (1000, 1000)
    assert sandbox_runtime.SANDBOX_DEFAULT_MEMORY_MB == 256
    assert sandbox_runtime.SANDBOX_DEFAULT_CPUS == 1.0
    assert sandbox_runtime.SANDBOX_PIDS_LIMIT == 64
    assert sandbox_runtime.SANDBOX_NOFILE_LIMIT == 1024
    assert sandbox_runtime.SANDBOX_STOP_TIMEOUT_SECONDS == 1
    assert sandbox_runtime.SANDBOX_SCRATCH_MIN_BYTES == 1024 * 1024
    assert sandbox_runtime.SANDBOX_SCRATCH_MAX_BYTES == 100 * 1024 * 1024


def test_every_runtime_enum_member_has_exactly_one_config():
    # The browser runtime is configured separately (app/workers/browser_support.py):
    # it needs network access and is never selectable through the public sandbox API.
    assert set(SANDBOX_RUNTIMES) == {member.value for member in SandboxRuntime} - {"browser"}


def test_request_schema_accepts_exactly_the_configured_runtimes():
    for name in SANDBOX_RUNTIMES:
        assert SandboxCreateRequest(runtime=name, command="x").runtime == name
    with pytest.raises(ValidationError):
        SandboxCreateRequest(runtime="bash", command="x")


def test_runtime_config_is_immutable():
    with pytest.raises(TypeError):
        SANDBOX_RUNTIMES["bash"] = SandboxRuntimeConfig("bash", "/bin/bash", "-c")  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        SANDBOX_RUNTIMES["python"].image = "evil:latest"  # type: ignore[misc]


@pytest.mark.parametrize("name", ["bash", "", "Python", "python ", "../node"])
def test_unknown_runtime_fails_closed(name):
    with pytest.raises(ValueError, match="Unsupported runtime"):
        get_sandbox_runtime(name)


def test_build_docker_run_args_rejects_unknown_runtime(tmp_path):
    sandbox = SimpleNamespace(id=1, runtime="bash")
    with pytest.raises(ValueError, match="Unsupported runtime"):
        tasks._build_docker_run_args(sandbox, tmp_path)


def test_interpreters_are_absolute_and_permitted_by_the_apparmor_profile():
    profile = APPARMOR_PROFILE.read_text()
    for config in SANDBOX_RUNTIMES.values():
        assert config.interpreter.startswith("/")
        assert ".." not in config.interpreter
        assert re.search(
            rf"^\s*{re.escape(config.interpreter)} ix,$", profile, re.MULTILINE
        ), f"{config.interpreter} is not executable under the AppArmor profile"


def test_worker_module_holds_no_duplicate_runtime_definitions():
    source = TASKS_SOURCE.read_text()
    for config in SANDBOX_RUNTIMES.values():
        assert config.image not in source
        assert config.interpreter not in source
    assert not re.search(r"^_?SANDBOX_[A-Z_]+\s*(:[^=]+)?=", source, re.MULTILINE)
    assert not hasattr(tasks, "_SANDBOX_RUNTIMES")

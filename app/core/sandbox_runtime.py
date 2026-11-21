"""Single source of truth for sandbox runtime configuration.

Everything that defines *what* a sandbox container runs and the fixed
limits it runs under lives here: runtime images, interpreter paths,
in-container paths, the sandbox user and static resource limits. The
worker (``app.workers.tasks``) only assembles the ``docker run`` command
from these values.

Deployment-specific settings (workspace root, seccomp and AppArmor profile
names) stay in ``app.core.config.Settings`` because they vary per host.
"""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from app.domain.sandbox.models import SandboxRuntime


@dataclass(frozen=True, slots=True)
class SandboxRuntimeConfig:
    """Image, interpreter and eval flag for one sandbox runtime."""

    image: str
    # Absolute path, passed as --entrypoint; never resolved through PATH.
    interpreter: str
    # Flag that makes the interpreter evaluate the submitted command.
    eval_flag: str


# The interpreter is always passed as an absolute --entrypoint and never
# resolved through the image's own ENTRYPOINT or PATH. node:20-slim ships
# ENTRYPOINT ["docker-entrypoint.sh"], a /bin/sh script: the docker-sandbox
# AppArmor profile only permits executing the interpreters themselves, so
# launching through that wrapper fails with "Permission denied". Both paths
# are covered by the profile's `/usr/local/bin/{python3,node} ix` rules
# (app/sandbox/apparmor-profile); change them together.
SANDBOX_RUNTIMES: Mapping[str, SandboxRuntimeConfig] = MappingProxyType(
    {
        SandboxRuntime.python.value: SandboxRuntimeConfig(
            image="python:3.12-slim",
            interpreter="/usr/local/bin/python3",
            eval_flag="-c",
        ),
        SandboxRuntime.node.value: SandboxRuntimeConfig(
            image="node:20-slim",
            interpreter="/usr/local/bin/node",
            eval_flag="-e",
        ),
    }
)

# Submitted files are bind-mounted read-only here.
SANDBOX_SRC_MOUNT = "/workspace/src"

# The only writable location in a sandbox container. It must be /tmp: the
# docker-sandbox AppArmor profile grants `/tmp/** rw` but only
# `/workspace/** r`, so a tmpfs anywhere under /workspace is denied writes
# by the profile regardless of its ownership.
SANDBOX_SCRATCH_DIR = "/tmp"

# Security: non-root user inside container.
SANDBOX_UID = 1000
SANDBOX_GID = 1000

# Fallbacks when a sandbox row carries no explicit limit.
SANDBOX_DEFAULT_MEMORY_MB = 256
SANDBOX_DEFAULT_CPUS = 1.0

# Upper bound a request may ask for (app/schemas/sandbox.py). The orphan
# reaper uses it as the deadline for anything whose row no longer exists.
SANDBOX_MAX_TIMEOUT_SECONDS = 300

# Fixed per-container limits.
SANDBOX_PIDS_LIMIT = 64
SANDBOX_NOFILE_LIMIT = 1024
SANDBOX_STOP_TIMEOUT_SECONDS = 1

# Cleanup of a timed-out/cancelled container (`docker rm --force`). Docker
# escalates a stuck removal after ~10 seconds, so the CLI gets comfortably
# longer than that before the worker gives up on it.
SANDBOX_CLEANUP_TIMEOUT_SECONDS = 20
SANDBOX_CLEANUP_PROBE_TIMEOUT_SECONDS = 5
SANDBOX_CLEANUP_STDERR_LOG_BYTES = 500

# How often the worker running a container re-reads its sandbox row to see
# a user termination. This bounds how long a terminated container keeps
# running; each poll is one primary-key lookup.
SANDBOX_TERMINATION_POLL_SECONDS = 1.0

# Bounds around ONE process_sandbox task, layered so each fires only if the
# one before it failed (all are offsets added to the row's timeout_seconds):
#   1. timeout_seconds            -- the container's own execution deadline.
#   2. + deadline grace           -- asyncio deadline over workspace prep +
#      container run + cleanup. Longer than one full kill/remove/probe
#      cycle, so ordinary timeout cleanup is never interrupted. This is the
#      bound that is enforced on the threads pool.
#   3. + soft-limit grace         -- Celery soft time limit. Leaves room for
#      the second cleanup cycle that cancellation at (2) triggers.
#   4. + hard-limit margin        -- Celery hard time limit (prefork only).
# The hard limit stays below timeout_seconds + the default
# sandbox_reaper_grace_seconds, so the orphan reaper only ever sees work
# whose worker is already gone.
_SANDBOX_CLEANUP_CYCLE_SECONDS = (
    SANDBOX_CLEANUP_TIMEOUT_SECONDS + SANDBOX_CLEANUP_PROBE_TIMEOUT_SECONDS
)
SANDBOX_TASK_DEADLINE_GRACE_SECONDS = _SANDBOX_CLEANUP_CYCLE_SECONDS + 5
SANDBOX_TASK_SOFT_LIMIT_GRACE_SECONDS = (
    SANDBOX_TASK_DEADLINE_GRACE_SECONDS + _SANDBOX_CLEANUP_CYCLE_SECONDS + 5
)
SANDBOX_TASK_HARD_LIMIT_MARGIN_SECONDS = 30

# Scratch tmpfs is sized at twice the output cap, clamped to these bounds.
SANDBOX_SCRATCH_MIN_BYTES = 1024 * 1024
SANDBOX_SCRATCH_MAX_BYTES = 100 * 1024 * 1024


def get_sandbox_runtime(name: str) -> SandboxRuntimeConfig:
    """Return the configuration for ``name`` or fail closed."""
    config = SANDBOX_RUNTIMES.get(name)
    if config is None:
        raise ValueError(f"Unsupported runtime: {name}")
    return config


@dataclass(frozen=True)
class SandboxTaskLimits:
    """Wall-clock bounds for one process_sandbox task, in whole seconds."""

    deadline_seconds: int
    soft_seconds: int
    hard_seconds: int


def sandbox_task_time_limits(timeout_seconds: object) -> SandboxTaskLimits:
    """Derive the task bounds for a sandbox ``timeout_seconds``.

    The value is validated at the API (1..SANDBOX_MAX_TIMEOUT_SECONDS), but
    it is read back from storage here, so it is bounded again: anything that
    is not a real integer gets the maximum, and an out-of-range integer is
    clamped. A bad value can therefore never produce an unbounded or
    non-positive Celery limit.
    """
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int):
        timeout = SANDBOX_MAX_TIMEOUT_SECONDS
    else:
        timeout = min(max(timeout_seconds, 1), SANDBOX_MAX_TIMEOUT_SECONDS)

    soft = timeout + SANDBOX_TASK_SOFT_LIMIT_GRACE_SECONDS
    return SandboxTaskLimits(
        deadline_seconds=timeout + SANDBOX_TASK_DEADLINE_GRACE_SECONDS,
        soft_seconds=soft,
        hard_seconds=soft + SANDBOX_TASK_HARD_LIMIT_MARGIN_SECONDS,
    )


# Limits of the longest sandbox a request may ask for: the process_sandbox
# task's own defaults when a message carries no per-message limits.
SANDBOX_MAX_TASK_LIMITS = sandbox_task_time_limits(SANDBOX_MAX_TIMEOUT_SECONDS)


# Docker label scoping sandbox containers to one deployment (see
# Settings.sandbox_instance_id).
SANDBOX_INSTANCE_LABEL = "ai-agent.sandbox.instance"

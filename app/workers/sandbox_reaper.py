"""Orphan sandbox reaper.

A sandbox worker that dies hard (OOM kill, hard task time limit, host
loss, ``kill -9``) runs none of its own cleanup. It can leave behind:

* a sandbox row stuck in 'starting'/'running' -- the redelivered task
  sees a non-'queued' row and returns, so nothing ever finishes it;
* a container still running on the Docker daemon (``--rm`` only fires
  when the container exits, and the daemon outlives the worker);
* a workspace directory holding the user's submitted files.

``reap_orphan_sandboxes`` is the recovery path, run periodically by Celery
Beat on the ``sandbox`` queue (only the sandbox worker can reach Docker and
the workspace root). It relies on one invariant: a live worker kills its
container, removes its workspace and persists a terminal status within
``timeout_seconds`` plus a bounded cleanup time. Anything older than
``timeout_seconds + sandbox_reaper_grace_seconds`` therefore has no owner.

Safety:

* Rows are failed through a guarded, row-locked transition evaluated on
  the database clock, so a worker (or a user termination) that commits
  first wins and the reaper becomes a no-op.
* Only containers labelled ``ai-agent.sandbox.instance=<this deployment's
  SANDBOX_INSTANCE_ID>`` and named exactly ``ai-agent-sandbox-<id>-<12 hex>`` and
  directories named ``sandbox_<id>_<suffix>`` directly under the workspace
  root are ever touched; anything else is ignored, as is anything whose
  age cannot be determined.
* Each pass is bounded and idempotent; a failed removal is retried by the
  next pass.
"""
import asyncio
import re
import shutil
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.sandbox_runtime import (
    SANDBOX_CLEANUP_PROBE_TIMEOUT_SECONDS,
    SANDBOX_INSTANCE_LABEL,
    SANDBOX_MAX_TIMEOUT_SECONDS,
)
from app.database.session import new_worker_session_context
from app.repositories.sandbox_repository import SandboxEventRepository, SandboxRepository

logger = get_logger(__name__)

# User-facing wording only; the operational detail is in the event payload.
ABANDONED_ERROR = "The sandbox execution was interrupted and could not be completed."
ABANDONED_ERROR_TYPE = "SandboxAbandoned"

_CONTAINER_NAME_FILTER = "ai-agent-sandbox-"
_CONTAINER_NAME_RE = re.compile(r"ai-agent-sandbox-(\d{1,10})-[0-9a-f]{12}")
_WORKSPACE_NAME_RE = re.compile(r"sandbox_\d{1,10}_[A-Za-z0-9_]+")
# sandboxes.id is a 32-bit integer; a larger number cannot be one of ours.
_MAX_SANDBOX_ID = 2**31 - 1


REAPER_STATUS_KEY = "ops:sandbox_reaper"
REAPER_STATUS_TTL_SECONDS = 24 * 3600


def record_reaper_pass(report: "ReaperReport", redis_url: str, now: float | None = None) -> None:
    """Best-effort status record for monitoring (ephemeral Redis key, not a source
    of truth). ``last_ok_at`` only advances on a pass without errors, so a reaper
    that fails every pass (e.g. Docker unreachable) becomes visible."""
    import json

    import redis

    now = time.time() if now is None else now
    client = redis.Redis.from_url(redis_url, socket_timeout=3, socket_connect_timeout=3)
    try:
        previous = {}
        raw = client.get(REAPER_STATUS_KEY)
        if raw:
            try:
                previous = json.loads(raw)
            except ValueError:
                previous = {}
        status = {
            "last_run_at": now,
            "last_ok_at": now if report.errors == 0 else previous.get("last_ok_at"),
            "consecutive_error_passes": 0 if report.errors == 0 else int(previous.get("consecutive_error_passes", 0)) + 1,
            "last_report": report.as_dict(),
        }
        client.set(REAPER_STATUS_KEY, json.dumps(status), ex=REAPER_STATUS_TTL_SECONDS)
    finally:
        client.close()


@dataclass
class ReaperReport:
    rows_failed: int = 0
    containers_removed: int = 0
    workspaces_removed: int = 0
    errors: int = 0

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass(frozen=True)
class SandboxContainer:
    name: str
    sandbox_id: int
    created_at: datetime


def parse_container_listing(output: str) -> list[SandboxContainer]:
    """Parse ``docker ps --format '{{.Names}}\\t{{.CreatedAt}}'`` output.

    Lines that are not exactly a sandbox container name, or whose creation
    time cannot be parsed, are dropped: an unknown container is never a
    removal candidate.
    """
    containers: list[SandboxContainer] = []
    for line in output.splitlines():
        name, _, created = line.partition("\t")
        match = _CONTAINER_NAME_RE.fullmatch(name.strip())
        if match is None or int(match.group(1)) > _MAX_SANDBOX_ID:
            continue
        try:
            # e.g. "2026-11-15 01:16:47 +0500 +05"; the zone name is ignored.
            created_at = datetime.strptime(
                " ".join(created.split()[:3]), "%Y-%m-%d %H:%M:%S %z"
            )
        except ValueError:
            logger.warning(
                "sandbox_reaper_container_time_unparsed",
                extra={"container_name": name, "created_at": created[:64]},
            )
            continue
        containers.append(SandboxContainer(name, int(match.group(1)), created_at))
    return containers


async def list_sandbox_containers() -> list[SandboxContainer]:
    """List sandbox containers in any state. Raises when Docker is unreachable."""
    proc = await asyncio.create_subprocess_exec(
        "docker", "ps", "--all", "--no-trunc",
        "--filter", f"name={_CONTAINER_NAME_FILTER}",
        # Only this deployment's containers: ids collide across deployments.
        "--filter", f"label={SANDBOX_INSTANCE_LABEL}={get_settings().sandbox_instance_id}",
        "--format", "{{.Names}}\t{{.CreatedAt}}",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=SANDBOX_CLEANUP_PROBE_TIMEOUT_SECONDS
        )
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(
            "docker ps failed: "
            + (stderr or b"").decode("utf-8", errors="replace").strip()[:200]
        )
    return parse_container_listing(stdout.decode("utf-8", errors="replace"))


async def _fail_abandoned_rows(grace_seconds: float, limit: int) -> list[int]:
    async with new_worker_session_context() as session:
        repo = SandboxRepository(session)
        events = SandboxEventRepository(session)
        failed_ids = await repo.fail_abandoned(grace_seconds, limit, ABANDONED_ERROR)
        failed_at = datetime.now(timezone.utc).isoformat()
        for sandbox_id in failed_ids:
            await events.add_idempotent(
                sandbox_id=sandbox_id,
                sequence=await events.get_max_sequence(sandbox_id) + 1,
                event_type="sandbox_failed",
                payload={
                    "sandbox_id": sandbox_id,
                    "error_type": ABANDONED_ERROR_TYPE,
                    "error_message": ABANDONED_ERROR,
                    "failed_at": failed_at,
                },
            )
        await session.commit()
    for sandbox_id in failed_ids:
        logger.warning("sandbox_reaper_row_failed", extra={"sandbox_id": sandbox_id})
    return failed_ids


async def _orphan_containers(grace_seconds: float, limit: int) -> list[SandboxContainer]:
    containers = await list_sandbox_containers()
    if not containers:
        return []
    async with new_worker_session_context() as session:
        timeouts = await SandboxRepository(session).get_timeouts(
            {c.sandbox_id for c in containers}
        )
    now = datetime.now(timezone.utc)
    orphans = [
        c
        for c in containers
        # A container whose row is gone gets the longest timeout a sandbox
        # can have, never a shorter one.
        if (now - c.created_at).total_seconds()
        > timeouts.get(c.sandbox_id, SANDBOX_MAX_TIMEOUT_SECONDS) + grace_seconds
    ]
    orphans.sort(key=lambda c: c.created_at)
    return orphans[:limit]


def _remove_orphan_workspaces(root: Path, max_age_seconds: float, limit: int) -> int:
    """Remove workspace directories no live execution can still own."""
    if not root.is_absolute() or not root.is_dir():
        return 0
    cutoff = time.time() - max_age_seconds
    removed = 0
    for entry in sorted(root.iterdir()):
        if removed >= limit:
            break
        if _WORKSPACE_NAME_RE.fullmatch(entry.name) is None:
            continue
        try:
            if entry.is_symlink() or not entry.is_dir():
                continue
            if entry.lstat().st_mtime > cutoff:
                continue
            shutil.rmtree(entry)
        except OSError as exc:
            logger.warning(
                "sandbox_reaper_workspace_cleanup_failed",
                extra={"workspace": entry.name, "error": str(exc)},
            )
            continue
        removed += 1
        logger.warning("sandbox_reaper_workspace_removed", extra={"workspace": entry.name})
    return removed


async def reap_orphan_sandboxes(
    remove_container: Callable[[str], Awaitable[None]],
    limit: int | None = None,
) -> ReaperReport:
    """One bounded reaper pass. Safe to run concurrently and repeatedly.

    The three steps are independent: a failure in one (for example Docker
    being unreachable) is counted and logged, and the others still run.
    ``remove_container`` is the worker's own best-effort ``docker rm
    --force`` helper, which never raises.
    """
    settings = get_settings()
    grace = settings.sandbox_reaper_grace_seconds
    batch = max(limit if limit is not None else settings.sandbox_reaper_batch_size, 0)
    report = ReaperReport()
    if batch == 0:
        return report

    try:
        report.rows_failed = len(await _fail_abandoned_rows(grace, batch))
    except Exception:
        report.errors += 1
        logger.error("sandbox_reaper_rows_error", exc_info=True)

    try:
        orphans = await _orphan_containers(grace, batch)
        for container in orphans:
            logger.warning(
                "sandbox_reaper_container_orphaned",
                extra={
                    "container_name": container.name,
                    "sandbox_id": container.sandbox_id,
                    "container_created_at": container.created_at.isoformat(),
                },
            )
        # Concurrent so a batch of slow removals still fits one task slot.
        await asyncio.gather(*(remove_container(c.name) for c in orphans))
        report.containers_removed = len(orphans)
    except Exception:
        report.errors += 1
        logger.error("sandbox_reaper_containers_error", exc_info=True)

    try:
        report.workspaces_removed = await asyncio.to_thread(
            _remove_orphan_workspaces,
            Path(settings.sandbox_workspace_root),
            SANDBOX_MAX_TIMEOUT_SECONDS + grace,
            batch,
        )
    except Exception:
        report.errors += 1
        logger.error("sandbox_reaper_workspaces_error", exc_info=True)

    if report.rows_failed or report.containers_removed or report.workspaces_removed or report.errors:
        logger.warning("sandbox_reaper_pass", extra=report.as_dict())
    return report

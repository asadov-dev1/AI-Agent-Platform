"""Code workspace jobs: ``code_clone`` (clone or sync a repository) and
``code_index`` (build the code index).

Both run in the worker under the job deadline. Git runs as a bounded
subprocess; indexing parses in a thread. A clone that fails leaves the
project ``failed`` with a user-safe message and removes the partial
checkout, so a retry (delete + reconnect) starts clean.
"""
import asyncio
from datetime import datetime, timezone

from app.code import git as gitlib
from app.code.crypto import TokenCryptoError, decrypt_token
from app.code.indexer import index_checkout
from app.code.workspace import Layout, WorkspaceError, remove_tree
from app.core.config import get_settings
from app.core.logging import get_logger
from app.repositories.code_repository import CodeRepository
from app.repositories.job_repository import JobRepository
from app.services.code_project_service import CODE_CLONE_JOB, CODE_INDEX_JOB
from app.services.memory_service import MemoryService
from app.services.notification_service import NotificationService
from app.workers.jobs import JobHandler, register_job_handler

logger = get_logger(__name__)


def _dir_size_mb(path) -> float:
    total = 0
    for p in path.rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
        except OSError:
            pass
    return total / (1024 * 1024)


async def _auth_for(session, settings, project):
    if project.connection_id is None:
        return None
    connection = await CodeRepository(session).get_connection(project.connection_id, project.owner_id)
    if connection is None:
        return None
    try:
        return connection.provider, decrypt_token(settings, connection.token_ciphertext)
    except TokenCryptoError as exc:
        raise gitlib.GitError(str(exc)) from exc


async def _clone_run(session, job) -> None:
    settings = get_settings()
    repo = CodeRepository(session)
    project = await repo.get_project_unscoped(job.payload.get("code_project_id"))
    if project is None:
        return
    layout = Layout(settings)
    layout.ensure_root()
    checkout = layout.repo_dir(project.id)
    sync = bool(job.payload.get("sync"))
    ref = gitlib.validate_remote_url(f"https://{project.host}/{project.repo_path}", frozenset(settings.code_hosts))
    auth = await _auth_for(session, settings, project)
    git = gitlib.Git(checkout, layout.home, settings.code_git_timeout_seconds)
    if sync and checkout.exists():
        await gitlib.fetch_default(git, ref.clone_url, project.default_branch, auth=auth,
                                   timeout=settings.code_clone_timeout_seconds)
        await git._run("checkout", "--force", "--detach", f"refs/remotes/origin/{project.default_branch}")
    else:
        if checkout.exists():
            await asyncio.to_thread(remove_tree, checkout, layout.root)
        checkout.parent.mkdir(parents=True, exist_ok=True)
        await gitlib.clone(
            ref, checkout, home=layout.home, auth=auth, branch=project.default_branch,
            depth=settings.code_clone_depth, timeout=settings.code_clone_timeout_seconds,
        )
        # A clone's HEAD sits on the branch; detach so worktrees can branch from the commit freely.
        await git._run("checkout", "--detach")
        size = await asyncio.to_thread(_dir_size_mb, checkout)
        if size > settings.code_max_repo_mb:
            raise WorkspaceError(f"Repository is {size:.0f} MB, over the {settings.code_max_repo_mb} MB limit")
    project.base_commit = await git.head()
    project.status, project.error = "ready", None
    project.index_status, project.index_error = "indexing", None
    await JobRepository(session).enqueue(CODE_INDEX_JOB, {"code_project_id": project.id}, project.owner_id)
    await session.commit()


async def _clone_failure(session, job, status: str, error: str) -> None:
    project = await CodeRepository(session).get_project_unscoped(job.payload.get("code_project_id"))
    if project is None:
        return
    message = error[:400]
    if job.payload.get("sync") and project.status == "ready":
        project.index_status, project.index_error = "failed", f"Sync failed: {message}"
    else:
        project.status, project.error = "failed", message
        checkout = Layout(get_settings()).repo_dir(project.id)
        if checkout.exists():
            try:
                remove_tree(checkout, Layout(get_settings()).root)
            except WorkspaceError:
                pass
    await NotificationService(session).notify(
        project.owner_id, kind="code.failed", title=f"Could not set up {project.name}", body=message,
        resource_type="code_project", resource_id=project.id,
    )
    await session.commit()


async def _index_run(session, job) -> None:
    settings = get_settings()
    repo = CodeRepository(session)
    project = await repo.get_project_unscoped(job.payload.get("code_project_id"))
    if project is None or project.status != "ready":
        return
    layout = Layout(settings)
    result = await index_checkout(session, settings, project, layout.repo_dir(project.id), project.base_commit or "")
    project.index_status, project.index_error = "ready", None
    project.indexed_at = datetime.now(timezone.utc)
    # The architecture is also project memory, so chat and goal runs on this project start from it.
    if settings.enable_long_term_memory:
        try:
            async with session.begin_nested():
                await MemoryService(session, settings).save(
                    project.owner_id,
                    f"Repository {project.host}/{project.repo_path} architecture:\n{result['architecture_text']}",
                    kind="summary", source="agent", project_id=project.project_id,
                )
        except Exception:
            logger.warning("code_architecture_memory_failed", exc_info=True, extra={"code_project_id": project.id})
    if settings.enable_long_term_memory:
        from app.services.memory_intelligence_service import MEMORY_INGEST_JOB

        # Deterministic: the repository joins the knowledge graph.
        await JobRepository(session).enqueue(
            MEMORY_INGEST_JOB, {"source_type": "code_project", "source_id": project.id}, project.owner_id
        )
    await session.commit()


async def _index_failure(session, job, status: str, error: str) -> None:
    project = await CodeRepository(session).get_project_unscoped(job.payload.get("code_project_id"))
    if project is not None:
        project.index_status, project.index_error = "failed", error[:400]
        await session.commit()


register_job_handler(
    CODE_CLONE_JOB,
    JobHandler(run=_clone_run, on_failure=_clone_failure, timeout_seconds=lambda: get_settings().code_clone_timeout_seconds + 60),
)
register_job_handler(
    CODE_INDEX_JOB,
    JobHandler(run=_index_run, on_failure=_index_failure, timeout_seconds=lambda: get_settings().code_index_timeout_seconds),
)

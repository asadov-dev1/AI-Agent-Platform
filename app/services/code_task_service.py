"""Coding tasks: an isolated branch + worktree per task, the agents' goal
run, diff, commit, rollback and discard.

Boundaries that matter:
* everything a task changes stays in its worktree/branch until the user
  approves and publishes it (app/services/code_publish_service.py);
* a manual edit, commit or rollback is refused while the agents' run is
  executing, so a person and an agent never write the same tree at once;
* any change to the tree or history clears a previously given approval.
"""
import asyncio
import hashlib
import re
import secrets
from pathlib import Path

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.code import git as gitlib
from app.code.paths import is_sensitive_path
from app.code.review_static import BLOCKING, analyze_change, parse_diff, verdict_for
from app.code.workspace import remove_tree
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.code.models import CodeProject, CodeTask
from app.domain.workflows.models import RunStatus
from app.repositories.code_repository import CodeRepository
from app.repositories.workflow_repository import WorkflowRepository
from app.repositories.workspace_repository import ProjectMemberRepository
from app.schemas.code import CommitRequest, RollbackRequest, TaskCreate
from app.schemas.workflows import GoalRunRequest
from app.services.audit_service import AuditService
from app.services.code_workspace_service import CodeWorkspaceService
from app.services.workflow_service import WorkflowService


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:30] or "task"


class CodeTaskService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = CodeRepository(session)
        self.files = CodeWorkspaceService(session, self._settings)

    # --- plumbing ------------------------------------------------------------
    def git(self, project: CodeProject, task: CodeTask) -> gitlib.Git:
        return gitlib.Git(self.files.task_path(project, task), self.files.layout.home, self._settings.code_git_timeout_seconds)

    def _main_git(self, project: CodeProject) -> gitlib.Git:
        return gitlib.Git(self.files.repo_path(project), self.files.layout.home, self._settings.code_git_timeout_seconds)

    async def get(self, task_id: int, user_id: int) -> tuple[CodeTask, CodeProject]:
        task = await self._repo.get_task(task_id, user_id)
        if task is None:
            raise NotFoundError("Task not found")
        project = await self._repo.get_project(task.code_project_id, user_id)
        if project is None:
            raise NotFoundError("Code project not found")
        return task, project

    async def run_status(self, task: CodeTask) -> str | None:
        if task.run_id is None:
            return None
        run = await WorkflowRepository(self._session).get_run(task.run_id)
        return run.status if run is not None else None

    async def _require_idle(self, task: CodeTask) -> None:
        if await self.run_status(task) == RunStatus.running.value:
            raise ConflictError("The agents are working on this task right now; pause or cancel the run first")

    # --- create / view ----------------------------------------------------------
    async def create(self, user_id: int, payload: TaskCreate, request: Request | None = None) -> CodeTask:
        project = await self._repo.get_project(payload.code_project_id, user_id)
        if project is None:
            raise NotFoundError("Code project not found")
        if project.status != "ready" or not project.base_commit:
            raise ConflictError("The repository is not cloned yet")
        if await ProjectMemberRepository(self._session).get(project.project_id, user_id) is None:
            raise NotFoundError("Project not found")
        if await self._repo.count_live_tasks(user_id) >= self._settings.code_max_active_tasks_per_user:
            raise ConflictError(
                f"You already have {self._settings.code_max_active_tasks_per_user} open coding tasks; "
                "publish or discard some first"
            )
        branch = f"ai/{_slug(payload.title)}-{secrets.token_hex(3)}"
        task = await self._repo.add_task(
            owner_id=user_id, code_project_id=project.id, title=payload.title.strip(),
            description=payload.description.strip(), branch=branch, base_commit=project.base_commit, status="draft",
        )
        directory = self.files.task_path(project, task)
        try:
            directory.parent.mkdir(parents=True, exist_ok=True)
            await gitlib.worktree_add(self._main_git(project), directory, branch, project.base_commit)
            if payload.start_agents:
                goal = f"{payload.title.strip()}\n\n{payload.description.strip()}"[:4000]
                run = await WorkflowService(self._session, self._settings).start_goal_run(
                    user_id,
                    GoalRunRequest(
                        goal=goal if len(goal) >= 8 else goal.ljust(8, "."), project_id=project.project_id,
                        budget=payload.budget, require_plan_approval=payload.require_plan_approval,
                        critic_model=payload.critic_model,
                    ),
                    request,
                    config_extra={"mode": "coding", "code_task_id": task.id, "kind": payload.kind},
                )
                task.run_id, task.status = run.id, "running"
        except gitlib.GitError as exc:
            await self._cleanup_worktree(project, task)
            raise ConflictError(f"Could not create the task workspace: {exc}") from exc
        except Exception:
            await self._cleanup_worktree(project, task)
            raise
        await AuditService(self._session).record(
            "code.task.create", actor_user_id=user_id, resource_type="code_task", resource_id=task.id,
            details={"code_project_id": project.id, "branch": branch, "kind": payload.kind, "agents": payload.start_agents},
            request=request,
        )
        await self._session.refresh(task)
        return task

    async def _cleanup_worktree(self, project: CodeProject, task: CodeTask) -> None:
        main = self._main_git(project)
        await gitlib.worktree_remove(main, self.files.task_path(project, task))
        await gitlib.delete_branch(main, task.branch)

    async def detail(self, task: CodeTask, project: CodeProject) -> dict:
        head, dirty = None, False
        if self.files.task_path(project, task).is_dir() and task.status not in ("discarded",):
            try:
                git = self.git(project, task)
                head, dirty = await git.head(), await git.is_dirty()
            except gitlib.GitError:
                pass
        data = {c.name: getattr(task, c.name) for c in task.__table__.columns}
        return {**data, "head_commit": head, "dirty": dirty, "run_status": await self.run_status(task)}

    # --- diff ------------------------------------------------------------------
    async def diff(self, task: CodeTask, project: CodeProject) -> dict:
        git = self.git(project, task)
        files = await git.changed_files(task.base_commit)
        text = await git.diff(task.base_commit)
        cap = self._settings.code_max_diff_bytes
        rows = await git.numstat(task.base_commit)
        return {
            "base_commit": task.base_commit, "head_commit": await git.head(), "dirty": await git.is_dirty(),
            "diff": text[:cap], "truncated": len(text) > cap,
            "files": [{"status": s, "path": p, "sensitive": is_sensitive_path(p)} for s, p in files],
            "additions": sum(a for a, _, _ in rows), "deletions": sum(d for _, d, _ in rows),
            "diff_sha256": hashlib.sha256(text.encode()).hexdigest(),
        }

    async def current_state(self, task: CodeTask, project: CodeProject) -> tuple[str, str, list[dict]]:
        """(full diff text, sha256, static findings) of the tree as it is now."""
        git = self.git(project, task)
        changed = await git.changed_files(task.base_commit)
        text = await git.diff(task.base_commit)
        contents: dict[str, str] = {}
        for status, path in changed[:60]:
            if status == "D":
                continue
            try:
                body, _ = await self.files.read(self.files.task_path(project, task), path)
            except (ValidationAppError, NotFoundError):
                continue
            contents[path] = body
        findings = [f.as_dict() for f in analyze_change(parse_diff(text), contents)]
        return text, hashlib.sha256(text.encode()).hexdigest(), findings

    # --- commit / rollback / discard -------------------------------------------------
    async def commit(self, task_id: int, user_id: int, payload: CommitRequest, request: Request | None = None) -> tuple[str, str]:
        task, project = await self.get(task_id, user_id)
        self.files._editable(task)
        await self._require_idle(task)
        git = self.git(project, task)
        if not await git.changed_files(task.base_commit) or not await git.is_dirty():
            raise ConflictError("There is nothing to commit")
        text, digest, findings = await self.current_state(task, project)
        verdict = verdict_for(findings)
        flagged = [f for f in findings if f["severity"] in BLOCKING or f["category"] == "sensitive"]
        if flagged and not payload.acknowledge_findings:
            raise ConflictError(
                f"The change has {len(flagged)} blocking or sensitive finding(s) "
                f"({', '.join(sorted({f['rule'] for f in flagged})[:5])}); fix them or acknowledge to commit anyway"
            )
        commit = await git.commit(
            payload.message.strip(), self._settings.code_commit_author_name, self._settings.code_commit_author_email
        )
        self.files.invalidate_approval(task)
        task.review_verdict = verdict
        await self._repo.add_review(
            task_id=task.id, owner_id=user_id, diff_sha256=digest, head_commit=commit, verdict=verdict,
            findings=findings, summary="Automatic static check at commit time.", reviewer_note="static only",
        )
        await AuditService(self._session).record(
            "code.task.commit", actor_user_id=user_id, resource_type="code_task", resource_id=task.id,
            details={"commit": commit, "verdict": verdict, "acknowledged": bool(flagged)}, request=request,
        )
        return commit, verdict

    async def rollback(self, task_id: int, user_id: int, payload: RollbackRequest, request: Request | None = None) -> str:
        task, project = await self.get(task_id, user_id)
        self.files._editable(task)
        await self._require_idle(task)
        git = self.git(project, task)
        try:
            if payload.mode == "uncommitted":
                target = await git.head()
            else:
                if not payload.commit:
                    raise ValidationAppError("A commit id is required")
                target = gitlib.validate_sha(payload.commit)
                head = await git.head()
                if not (await git.is_ancestor(task.base_commit, target) and await git.is_ancestor(target, head)):
                    raise ValidationAppError("That commit is not part of this task's branch history")
            await git.reset_hard(target)
            await git.clean()
        except gitlib.GitError as exc:
            raise ConflictError(f"Rollback failed: {exc}") from exc
        self.files.invalidate_approval(task)
        await AuditService(self._session).record(
            "code.task.rollback", actor_user_id=user_id, resource_type="code_task", resource_id=task.id,
            details={"mode": payload.mode, "to": target}, request=request,
        )
        return target

    async def discard(self, task_id: int, user_id: int, request: Request | None = None) -> CodeTask:
        task, project = await self.get(task_id, user_id)
        if task.status in ("discarded", "published"):
            raise ConflictError("This task is already closed")
        run_status = await self.run_status(task)
        if run_status in ("queued", "running", "planned", "paused"):
            raise ConflictError("Cancel the agents' run first")
        await self._cleanup_worktree(project, task)
        directory = self.files.task_path(project, task)
        if directory.exists():
            await asyncio.to_thread(remove_tree, directory, self.files.layout.root)
        task.status = "discarded"
        self.files.invalidate_approval(task)
        await AuditService(self._session).record(
            "code.task.discard", actor_user_id=user_id, resource_type="code_task", resource_id=task.id,
            details={}, request=request,
        )
        await self._session.refresh(task)
        return task

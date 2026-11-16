"""Approval, pull-request preparation and publishing.

Publishing is the only step that leaves the platform, so it is gated:

1. a review of the CURRENT diff must exist (review is bound to a diff hash);
2. the user approves a specific commit, acknowledging blocking and
   sensitive findings explicitly;
3. the working tree must be clean and HEAD must still be that commit;
4. only then is the branch pushed (never forced, never the default
   branch) and a DRAFT pull/merge request opened.

Any later edit, commit or rollback clears the approval.
"""
from datetime import datetime, timezone

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.code import git as gitlib
from app.code import providers
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, ValidationAppError
from app.domain.code.models import CodeProject, CodeTask
from app.repositories.code_repository import CodeRepository
from app.schemas.code import ApproveRequest, PublishRequest
from app.services.audit_service import AuditService
from app.services.code_connection_service import CodeConnectionService
from app.services.code_task_service import CodeTaskService


class CodePublishService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = CodeRepository(session)
        self._tasks = CodeTaskService(session, self._settings)

    async def _clean_head(self, task: CodeTask, project: CodeProject) -> tuple[gitlib.Git, str]:
        git = self._tasks.git(project, task)
        await git.stage_all()
        if await git.is_dirty():
            raise ConflictError("There are uncommitted changes; commit or roll them back first")
        head = await git.head()
        if head == task.base_commit:
            raise ConflictError("This task has no commits to publish")
        return git, head

    async def approve(self, task_id: int, user_id: int, payload: ApproveRequest, request: Request | None = None) -> CodeTask:
        task, project = await self._tasks.get(task_id, user_id)
        self._tasks.files._editable(task)
        await self._tasks._require_idle(task)
        git, head = await self._clean_head(task, project)
        if head != payload.commit:
            raise ConflictError("The branch moved; reload and approve the current commit")
        _, digest, _ = await self._tasks.current_state(task, project)
        review = await self._repo.latest_review(task.id)
        if review is None or review.diff_sha256 != digest:
            raise ConflictError("Run a review of the current changes before approving")
        sensitive = [f for f in review.findings if f.get("category") == "sensitive"]
        blocking = [f for f in review.findings if f.get("severity") in ("critical", "high")]
        if blocking and not payload.accept_blocked:
            raise ConflictError(f"The review has {len(blocking)} critical/high finding(s); accept them explicitly or fix them")
        if sensitive and not payload.acknowledge_sensitive:
            raise ConflictError("The change touches sensitive files; acknowledge that explicitly")
        task.approved_commit, task.approved_at = head, datetime.now(timezone.utc)
        task.approved_acknowledged = (["blocking_findings"] if blocking else []) + (["sensitive_paths"] if sensitive else [])
        await AuditService(self._session).record(
            "code.task.approve", actor_user_id=user_id, resource_type="code_task", resource_id=task.id,
            details={"commit": head, "acknowledged": task.approved_acknowledged, "review_id": review.id}, request=request,
        )
        return task

    async def revoke(self, task_id: int, user_id: int, request: Request | None = None) -> CodeTask:
        task, _ = await self._tasks.get(task_id, user_id)
        self._tasks.files.invalidate_approval(task)
        await AuditService(self._session).record(
            "code.task.approval_revoked", actor_user_id=user_id, resource_type="code_task", resource_id=task.id,
            details={}, request=request,
        )
        return task

    async def prepare_pull_request(self, task_id: int, user_id: int) -> CodeTask:
        task, project = await self._tasks.get(task_id, user_id)
        self._tasks.files._editable(task)
        git, head = await self._clean_head(task, project)
        commits = await git.log(task.base_commit)
        review = await self._repo.latest_review(task.id)
        body = [task.description.strip()[:3000], "", "## Changes"]
        body += [f"- {c['subject']} ({c['sha'][:8]})" for c in commits] or ["- (no commits)"]
        if task.summary:
            body += ["", "## Agent summary", task.summary[:3000]]
        if review is not None:
            body += ["", "## Review", f"Verdict: {review.verdict}. {review.summary}"[:1500]]
        body += ["", "_Prepared with the AI Agent Platform. Review before merging._"]
        existing = task.pull_request or {}
        task.pull_request = {
            **existing, "status": existing.get("status", "prepared"), "title": existing.get("title") or task.title,
            "body": existing.get("body") or "\n".join(body), "base": project.default_branch, "head": task.branch,
            "commits": commits[:30],
        }
        return task

    async def edit_pull_request(self, task_id: int, user_id: int, title: str, body: str) -> CodeTask:
        task, _ = await self._tasks.get(task_id, user_id)
        if not task.pull_request:
            raise ConflictError("Prepare the pull request first")
        if task.pull_request.get("url"):
            raise ConflictError("The pull request is already open")
        task.pull_request = {**task.pull_request, "title": title.strip(), "body": body}
        return task

    async def publish(self, task_id: int, user_id: int, payload: PublishRequest, request: Request | None = None) -> CodeTask:
        task, project = await self._tasks.get(task_id, user_id)
        self._tasks.files._editable(task)
        await self._tasks._require_idle(task)
        if not task.pull_request:
            raise ConflictError("Prepare the pull request first")
        if task.pull_request.get("url"):
            raise ConflictError("The pull request is already open")
        git, head = await self._clean_head(task, project)
        if not (task.approved_commit and task.approved_commit == head == payload.commit):
            raise ConflictError("The current commit has not been approved; approve it before publishing")
        if not project.can_push or project.connection_id is None:
            raise ConflictError("This repository is not connected with an account that can push")
        connections = CodeConnectionService(self._session, self._settings)
        connection = await connections.get(project.connection_id, user_id)
        token = await connections.use_token(connection)
        if not task.branch.startswith("ai/") or task.branch == project.default_branch:
            raise ConflictError("Refusing to push this branch")
        pr = dict(task.pull_request)
        try:
            if not pr.get("pushed_commit") == head:
                await gitlib.push(
                    git, f"https://{project.host}/{project.repo_path}.git", task.branch,
                    auth=(connection.provider, token), timeout=self._settings.code_clone_timeout_seconds,
                )
                pr["pushed_commit"] = head
                task.pull_request = pr
            opened = await providers.create_pull_request(
                self._settings, project.host, token, project.repo_path, head=task.branch, base=project.default_branch,
                title=pr["title"], body=pr["body"], draft=payload.draft,
            )
        except gitlib.GitError as exc:
            raise ConflictError(f"Push failed: {exc}") from exc
        except providers.ProviderError as exc:
            # The branch is pushed; the user can retry opening the pull request.
            task.pull_request = {**pr, "error": str(exc)[:300]}
            await self._session.commit()
            raise ConflictError(f"Branch pushed, but the pull request could not be opened: {exc}") from exc
        task.pull_request = {**pr, "status": "open", "url": opened.get("url"), "number": opened.get("number"),
                             "draft": payload.draft, "error": None}
        task.status = "published"
        await AuditService(self._session).record(
            "code.task.publish", actor_user_id=user_id, resource_type="code_task", resource_id=task.id,
            details={"commit": head, "branch": task.branch, "repo": f"{project.host}/{project.repo_path}", "pr": opened.get("url")},
            request=request,
        )
        return task

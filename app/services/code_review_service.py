"""Independent review of a coding task's change set.

Layers, each recorded in the review (a layer that could not run says so
instead of silently passing):

1. static     -- deterministic security/quality rules on the diff;
2. conflicts  -- overlap with other open tasks of the project, and (when
                 asked) merge conflicts with the upstream default branch;
3. tests      -- (when asked) the project's unittest suite in the sandbox
                 on the base commit and on the change; pass->fail is a
                 regression;
4. model      -- the independent reviewer agent (app/agents/code_reviewer.py).

The review is bound to the diff hash it examined; approval requires a
review of the diff as it is now.
"""
import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.code_reviewer import CodeReviewer, CodeReviewError
from app.clients.llm.base import LLMClient, LLMUsage
from app.code import git as gitlib
from app.code.review_static import Finding, dedupe, verdict_for
from app.code.workspace import remove_tree, snapshot_for_sandbox
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError
from app.domain.code.models import CodeProject, CodeReview, CodeTask
from app.repositories.code_repository import CodeRepository
from app.services.audit_service import AuditService
from app.services.code_exec_service import CodeExecService, wait_for_sandbox
from app.services.code_task_service import CodeTaskService

_TEST_PROFILE = "python_unittest"


class CodeReviewService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None, llm: LLMClient | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._llm = llm
        self._repo = CodeRepository(session)
        self._tasks = CodeTaskService(session, self._settings)

    def _client(self) -> LLMClient:
        if self._llm is None:
            from app.clients.llm.fallback_client import FallbackLLMClient
            from app.clients.llm.openrouter_client import OpenRouterClient

            self._llm = FallbackLLMClient(OpenRouterClient(self._settings), self._settings)
        return self._llm

    async def review(
        self, task: CodeTask, project: CodeProject, *, use_model: bool = True, include_tests: bool = False,
        check_upstream: bool = False, actor_user_id: int | None = None,
    ) -> tuple[CodeReview, LLMUsage]:
        usage = LLMUsage()
        text, digest, static_findings = await self._tasks.current_state(task, project)
        if not text.strip():
            raise ConflictError("There are no changes to review")
        findings = [Finding(**{**f, "source": f.get("source", "static")}) for f in static_findings]
        notes: list[str] = []
        git = self._tasks.git(project, task)

        findings += await self._conflict_findings(task, project, git, check_upstream, notes)
        tests = None
        if include_tests:
            tests, extra = await self._run_tests(task, project)
            findings += extra
            if tests.get("note"):
                notes.append(tests["note"])

        summary = ""
        model_name = None
        if use_model:
            model_name = self._settings.code_review_model or self._settings.model_for_medium_complexity
            if not self._settings.code_review_model:
                notes.append("CODE_REVIEW_MODEL is not set: the reviewer used the platform's default model.")
            try:
                reviewer = CodeReviewer(self._client(), model=model_name)
                model_findings, summary, usage = await reviewer.review(
                    task=f"{task.title}\n{task.description}", diff=text, static_findings=[f.as_dict() for f in findings]
                )
                findings += model_findings
            except CodeReviewError as exc:
                notes.append(f"Model review unavailable: {exc.message}")
                model_name = None
        findings = dedupe(findings)
        as_dicts = [f.as_dict() for f in findings]
        verdict = verdict_for(as_dicts)
        if not summary:
            counts = {s: sum(1 for f in findings if f.severity == s) for s in ("critical", "high", "medium", "low", "info")}
            summary = "Static review: " + (", ".join(f"{n} {s}" for s, n in counts.items() if n) or "no findings") + "."
        head = await git.head()
        review = await self._repo.add_review(
            task_id=task.id, owner_id=task.owner_id, diff_sha256=digest, head_commit=head, verdict=verdict,
            findings=as_dicts, summary=summary[:2000], tests=tests, reviewer_model=model_name,
            reviewer_note=" ".join(notes)[:300] or None,
        )
        task.review_verdict = verdict
        await AuditService(self._session).record(
            "code.task.review", actor_user_id=actor_user_id or task.owner_id, resource_type="code_task",
            resource_id=task.id, details={"verdict": verdict, "findings": len(as_dicts), "model": bool(model_name), "tests": bool(tests)},
        )
        return review, usage

    async def _conflict_findings(self, task, project, git, check_upstream: bool, notes: list[str]) -> list[Finding]:
        out: list[Finding] = []
        mine = {p for _, p in await git.changed_files(task.base_commit)}
        for other in await self._repo.live_tasks_of_project(project.id, task.id):
            if not self._tasks.files.task_path(project, other).is_dir():
                continue
            try:
                theirs = {p for _, p in await self._tasks.git(project, other).changed_files(other.base_commit)}
            except gitlib.GitError:
                continue
            for path in sorted(mine & theirs)[:10]:
                out.append(Finding("medium", "conflict", "conflict.open_task",
                                   f"Also changed by open task #{other.id} ('{other.title[:60]}'); merging both may conflict", path))
        if check_upstream:
            try:
                main = self._tasks._main_git(project)
                connection = await self._repo.get_connection(project.connection_id, project.owner_id) if project.connection_id else None
                auth = None
                if connection is not None:
                    from app.services.code_connection_service import CodeConnectionService

                    auth = (connection.provider, await CodeConnectionService(self._session, self._settings).use_token(connection))
                upstream = await gitlib.fetch_default(
                    main, f"https://{project.host}/{project.repo_path}.git", project.default_branch, auth=auth,
                    timeout=self._settings.code_git_timeout_seconds,
                )
                if upstream != task.base_commit:
                    conflicts = await git.merge_conflicts(upstream)
                    if conflicts is None:
                        notes.append("Upstream conflict check could not be completed.")
                    for path in (conflicts or [])[:10]:
                        out.append(Finding("high", "conflict", "conflict.upstream",
                                           f"Conflicts with the upstream {project.default_branch} branch", path))
                    if conflicts == []:
                        notes.append("Upstream moved but merges cleanly.")
                else:
                    notes.append("Upstream has not moved since the task started.")
            except Exception as exc:  # network/provider trouble must not fail the review
                notes.append(f"Upstream check failed: {str(exc)[:120]}")
        return out

    async def _run_tests(self, task: CodeTask, project: CodeProject) -> tuple[dict, list[Finding]]:
        """Unittest discovery on the base commit and on the change, in the sandbox."""
        files = self._tasks.files
        root = files.task_path(project, task)
        result: dict = {"profile": _TEST_PROFILE, "head": None, "base": None}
        base_dir = files.layout.project_dir(project.id) / "tasks" / f"{task.id}-base"
        main = self._tasks._main_git(project)
        head_sb = await self._submit(task, project, root)
        try:
            await gitlib.worktree_add_detached(main, base_dir, task.base_commit)
            base_sb = await self._submit(task, project, base_dir)
        except BaseException:
            await gitlib.worktree_remove(main, base_dir)
            raise
        await self._session.commit()
        try:
            head_done, base_done = await asyncio.gather(
                wait_for_sandbox(head_sb, self._settings.code_run_wait_seconds),
                wait_for_sandbox(base_sb, self._settings.code_run_wait_seconds),
            )
        finally:
            await gitlib.worktree_remove(main, base_dir)
            if base_dir.exists():
                await asyncio.to_thread(remove_tree, base_dir, files.layout.root)
        findings: list[Finding] = []
        for key, sb in (("head", head_done), ("base", base_done)):
            result[key] = {
                "sandbox_id": sb.id if sb else None, "status": sb.status if sb else "missing",
                "exit_code": sb.exit_code if sb else None, "output_tail": ((sb.stdout or "") + (sb.stderr or ""))[-1500:] if sb else "",
            }
        h, b = result["head"], result["base"]
        if h["status"] == "completed" and h["exit_code"] == 0:
            pass
        elif b["status"] == "completed" and b["exit_code"] == 0:
            findings.append(Finding("high", "regression", "tests.regression",
                                    "The test suite passes on the base commit but fails with this change"))
        elif h["status"] != "completed":
            result["note"] = f"Tests on the change did not complete ({h['status']})."
        else:
            findings.append(Finding("medium", "regression", "tests.failing",
                                    "The test suite fails with this change (it also failed on the base commit)"))
        return result, findings

    async def _submit(self, task, project, directory) -> int:
        service = CodeExecService(self._session, self._settings, lambda p, t: directory)
        _, sandbox = await service.submit(task, project, _TEST_PROFILE, {}, "user")
        return sandbox.id

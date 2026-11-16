"""Coding Environment support for goal runs with ``config.mode == "coding"``.

* ``coding_plan`` -- the deterministic plan (analyze -> implement -> verify)
  built from the task kind and the project's architecture summary.
* ``finalize_code_task`` -- after the steps succeeded: store the agents'
  summary and run the automatic independent review of the resulting diff
  (static + the reviewer agent). A review problem never fails the run.
* ``settle_code_task`` -- mirror the run's outcome on the task row.
"""
from app.agents.code_planner import plan_coding_task
from app.clients.llm.base import LLMClient, LLMUsage
from app.code.architecture import render_architecture
from app.core.config import Settings
from app.core.exceptions import ConflictError
from app.core.logging import get_logger
from app.domain.code.models import CodeTask
from app.repositories.code_repository import CodeRepository
from app.services.code_review_service import CodeReviewService

logger = get_logger(__name__)
_SUMMARY_CHARS = 6000


async def coding_plan(session, task: CodeTask, kind: str, max_revisions: int):
    project = await CodeRepository(session).get_project_unscoped(task.code_project_id)
    architecture = render_architecture(project.architecture) if project is not None and project.architecture else ""
    return plan_coding_task(kind, architecture, max_revisions)


async def finalize_code_task(
    session, settings: Settings, task: CodeTask, output: str, llm: LLMClient
) -> tuple[LLMUsage, str]:
    """Returns (reviewer token usage, review outcome label for the decision log)."""
    task.summary = (output or "")[:_SUMMARY_CHARS]
    project = await CodeRepository(session).get_project_unscoped(task.code_project_id)
    if project is None:
        return LLMUsage(), "no_project"
    try:
        async with session.begin_nested():
            review, usage = await CodeReviewService(session, settings, llm=llm).review(task, project, use_model=True)
        return usage, review.verdict
    except ConflictError:
        return LLMUsage(), "no_changes"
    except Exception:
        logger.warning("code_task_review_failed", exc_info=True, extra={"task_id": task.id})
        return LLMUsage(), "review_failed"


def settle_code_task(task: CodeTask, succeeded: bool, error: str | None) -> None:
    if task.status in ("published", "discarded"):
        return
    task.status = "ready" if succeeded else "failed"
    task.error = None if succeeded else (error or "The agents' run failed")[:500]

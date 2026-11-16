"""Proactive project assistance.

Surfaces blockers, missing requirements, risks and useful next actions from
what the platform already knows about a project -- its goal runs, pending
approvals, autonomous projects and memory conflicts. Deterministic
detectors over durable data: no model call, so it is free to run on every
page view and can never invent a problem.

Authorization: a project-scoped request requires membership AND passes the
same organization gate as any work in the project; everything is further
restricted to the caller's own runs, approvals, projects and memory.
Without a project the scope is the caller's own work across projects.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.domain.approvals.models import ApprovalStatus, ToolApproval
from app.domain.autonomy.models import LIVE_AUTONOMY_STATUSES, AutonomousProject
from app.domain.workflows.models import WorkflowRun
from app.repositories.memory_meta_repository import MemoryMetaRepository
from app.repositories.workspace_repository import ProjectMemberRepository
from app.services.organization_policy_service import OrganizationPolicyService

_SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}
_MAX_INSIGHTS = 30
_PARKED_AFTER = timedelta(hours=24)
_BUDGET_WARN = 0.8
_RECENT = timedelta(days=14)


def _insight(kind, severity, title, detail, resource_type, resource_id, action=None) -> dict:
    return {
        "kind": kind, "severity": severity, "title": title[:200], "detail": detail[:500],
        "resource_type": resource_type, "resource_id": resource_id, "action": action,
    }


def _ago(moment: datetime | None) -> timedelta:
    return datetime.now(timezone.utc) - moment if moment else timedelta(0)


class ProjectAssistantService:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def insights(self, user_id: int, project_id: int | None = None) -> list[dict]:
        if project_id is not None:
            if await ProjectMemberRepository(self._session).get(project_id, user_id) is None:
                raise NotFoundError("Project not found")
            await OrganizationPolicyService(self._session).ensure_can_chat(user_id, project_id)
        found: list[dict] = []
        runs = await self._recent_runs(user_id, project_id)
        found += self._run_insights(runs)
        found += await self._approval_insights(user_id, runs)
        found += await self._autonomy_insights(user_id, project_id)
        found += await self._memory_insights(user_id, project_id)
        found.sort(key=lambda i: _SEVERITY_ORDER[i["severity"]])
        return found[:_MAX_INSIGHTS]

    async def _recent_runs(self, user_id: int, project_id: int | None) -> list[WorkflowRun]:
        statement = select(WorkflowRun).where(
            WorkflowRun.user_id == user_id,
            WorkflowRun.trigger == "goal",
            WorkflowRun.created_at >= datetime.now(timezone.utc) - _RECENT,
        )
        if project_id is not None:
            statement = statement.where(WorkflowRun.project_id == project_id)
        return list((await self._session.execute(statement.order_by(WorkflowRun.id.desc()).limit(100))).scalars())

    def _run_insights(self, runs: list[WorkflowRun]) -> list[dict]:
        out: list[dict] = []
        # A failed run is a blocker only while nothing later completed the same goal.
        completed_goals = {r.goal for r in runs if r.status == "completed"}
        for run in runs:
            label = (run.goal or "")[:80]
            if run.status == "failed" and run.goal not in completed_goals:
                budget = (run.error or "").startswith("Stopped:")
                out.append(_insight(
                    "blocker", "warning", f"Goal run #{run.id} failed: {label}", run.error or "The run failed",
                    "workflow_run", run.id,
                    {"kind": "raise_budget_and_retry" if budget else "retry_run", "label":
                     "Raise the budget and retry" if budget else "Retry (finished steps are kept)"},
                ))
            elif run.status in ("planned", "paused") and _ago(run.created_at) > _PARKED_AFTER:
                what = "plan is waiting for your approval" if run.status == "planned" else "run is paused"
                out.append(_insight(
                    "blocker", "info", f"Goal run #{run.id}: {what}", label, "workflow_run", run.id,
                    {"kind": "review_plan" if run.status == "planned" else "resume_run",
                     "label": "Review the plan" if run.status == "planned" else "Resume the run"},
                ))
            for d in run.decisions or []:
                if d.get("kind") == "verification" and d.get("outcome") == "failed":
                    for req in d.get("requirements", []):
                        if not req.get("met"):
                            out.append(_insight(
                                "missing_requirement", "warning", f"Unmet requirement: {req.get('requirement', '')[:120]}",
                                f"Run #{run.id} could not show this: {req.get('gap') or 'not demonstrated'}",
                                "workflow_run", run.id,
                                {"kind": "refine_goal", "label": "Add detail or a source for this requirement and re-run"},
                            ))
                    break
        return out

    async def _approval_insights(self, user_id: int, runs: list[WorkflowRun]) -> list[dict]:
        ids = [r.id for r in runs if r.status in ("running", "planned", "paused", "queued")]
        if not ids:
            return []
        rows = (await self._session.execute(
            select(ToolApproval).where(
                ToolApproval.user_id == user_id, ToolApproval.workflow_run_id.in_(ids),
                ToolApproval.status == ApprovalStatus.pending.value,
            ).limit(20)
        )).scalars()
        return [
            _insight(
                "blocker", "warning", f"Waiting for your approval: {a.tool_id}",
                f"Run #{a.workflow_run_id} cannot continue until you decide ({a.risk_level} risk).",
                "approval", a.id, {"kind": "decide_approval", "label": "Review the request"},
            )
            for a in rows
        ]

    async def _autonomy_insights(self, user_id: int, project_id: int | None) -> list[dict]:
        statement = select(AutonomousProject).where(
            AutonomousProject.owner_id == user_id, AutonomousProject.status.in_(LIVE_AUTONOMY_STATUSES)
        )
        if project_id is not None:
            statement = statement.where(AutonomousProject.project_id == project_id)
        out: list[dict] = []
        for project in (await self._session.execute(statement.limit(20))).scalars():
            if project.status == "blocked":
                out.append(_insight(
                    "blocker", "critical", f"'{project.title}' is blocked", project.error or "A milestone failed",
                    "autonomous_project", project.id, {"kind": "resolve_milestone", "label": "Retry or skip the failed milestone"},
                ))
            elif project.status == "paused":
                out.append(_insight(
                    "next_action", "info", f"'{project.title}' is paused", project.error or "Paused by you",
                    "autonomous_project", project.id, {"kind": "resume_project", "label": "Resume the project"},
                ))
            for m in project.milestones:
                if m["status"] == "awaiting_approval":
                    out.append(_insight(
                        "blocker", "warning", f"Approve milestone '{m['title']}'",
                        f"'{project.title}' is waiting for your approval to start it.",
                        "autonomous_project", project.id, {"kind": "approve_milestone", "label": "Approve or reject"},
                    ))
            budget = project.budget or {}
            if budget.get("max_tokens") and project.total_tokens >= _BUDGET_WARN * budget["max_tokens"]:
                out.append(_insight(
                    "risk", "warning", f"'{project.title}' is near its token budget",
                    f"{project.total_tokens} of {budget['max_tokens']} tokens used.",
                    "autonomous_project", project.id, {"kind": "raise_budget", "label": "Pause and raise the budget"},
                ))
            if budget.get("max_cost_usd") and float(project.cost_usd) >= _BUDGET_WARN * budget["max_cost_usd"]:
                out.append(_insight(
                    "risk", "warning", f"'{project.title}' is near its cost budget",
                    f"${project.cost_usd} of ${budget['max_cost_usd']} used.",
                    "autonomous_project", project.id, {"kind": "raise_budget", "label": "Pause and raise the budget"},
                ))
        return out

    async def _memory_insights(self, user_id: int, project_id: int | None) -> list[dict]:
        if project_id is not None:
            return []  # conflicts are user-wide; shown in the unscoped view only
        open_conflicts = await MemoryMetaRepository(self._session).count_open_conflicts(user_id)
        if not open_conflicts:
            return []
        return [_insight(
            "next_action", "info", f"{open_conflicts} conflicting memories need a decision",
            "Contradicting facts reduce the quality of recalled context.", "memory", None,
            {"kind": "resolve_conflicts", "label": "Resolve conflicts"},
        )]

"""Research Lab service: research questions as saved, resumable,
exportable work built on the autonomous goal-run system.

A research is one ``research_sessions`` row plus the goal run that
executes it. Starting one creates both in a single transaction through
WorkflowService.start_goal_run, so quotas, goal-run caps, budgets, plan
approval, the job/outbox hand-off and audit are exactly those of any
goal run. Plan approval/editing, pause, resume, retry and cancel are the
goal-run endpoints (the research exposes its ``run_id``); this service
adds creation, updates of finished research, the source/claim library,
and export.
"""
from datetime import timezone

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError
from app.domain.research.models import ResearchSession
from app.domain.workflows.models import LIVE_RUN_STATUSES, WorkflowRun
from app.repositories.research_repository import ResearchRepository
from app.repositories.workflow_repository import WorkflowRepository
from app.research.export import EXPORT_FORMATS, export_report, safe_filename
from app.schemas.research import ResearchCreateRequest, ResearchUpdateRequest
from app.schemas.workflows import GoalRunRequest
from app.services.audit_service import AuditService
from app.services.workflow_service import WorkflowService
from app.tools.web_search_tool import search_configured

_UPDATE_CONTEXT_CHARS = 3000


def _title_from(question: str) -> str:
    text = " ".join(question.split())
    return text if len(text) <= 80 else text[:79].rstrip() + "…"


class ResearchService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = ResearchRepository(session)

    async def _start(
        self,
        user_id: int,
        *,
        question: str,
        goal: str,
        title: str,
        depth: str,
        project_id: int | None,
        budget,
        require_plan_approval: bool | None,
        critic_model: str | None,
        parent: ResearchSession | None,
        update_context: str | None,
        request: Request | None,
    ) -> ResearchSession:
        if not search_configured(self._settings):
            raise ConflictError(
                "Web search is not configured on this platform, so research cannot collect sources."
            )
        if await self._repo.count_active(user_id) >= self._settings.research_max_active_per_user:
            raise ConflictError(
                f"You already have {self._settings.research_max_active_per_user} unfinished research runs; "
                "finish or cancel some first"
            )
        extra = {"mode": "research", "depth": depth}
        if update_context:
            extra["update_context"] = update_context
        run = await WorkflowService(self._session, self._settings).start_goal_run(
            user_id,
            GoalRunRequest(
                goal=goal,
                project_id=project_id,
                budget=budget,
                require_plan_approval=require_plan_approval,
                critic_model=critic_model,
            ),
            request,
            config_extra=extra,
        )
        research = await self._repo.add(
            owner_id=user_id,
            project_id=project_id,
            parent_id=parent.id if parent else None,
            run_id=run.id,
            title=title,
            question=question,
            depth=depth,
            report_status="pending",
        )
        if parent is not None:
            await self._repo.copy_sources(
                parent.id, research.id, user_id, self._settings.research_max_sources
            )
        await AuditService(self._session).record(
            "research.create" if parent is None else "research.update",
            actor_user_id=user_id,
            resource_type="research",
            resource_id=research.id,
            details={"run_id": run.id, "depth": depth, "parent_id": parent.id if parent else None},
            request=request,
        )
        return research

    async def create(
        self, user_id: int, payload: ResearchCreateRequest, request: Request | None = None
    ) -> ResearchSession:
        return await self._start(
            user_id,
            question=payload.question.strip(),
            goal=payload.question.strip(),
            title=(payload.title or _title_from(payload.question)),
            depth=payload.depth,
            project_id=payload.project_id,
            budget=payload.budget,
            require_plan_approval=payload.require_plan_approval,
            critic_model=payload.critic_model,
            parent=None,
            update_context=None,
            request=request,
        )

    async def update_research(
        self, research_id: int, user_id: int, payload: ResearchUpdateRequest, request: Request | None = None
    ) -> ResearchSession:
        """A new research that continues a finished one: the earlier
        library is carried over (marked as such) and the agents are told
        to find what changed, re-checking rather than trusting the old
        findings."""
        parent = await self.get(research_id, user_id)
        if parent.report_status != "ready" or not parent.report:
            raise ConflictError("Only research with a finished report can be updated")
        question = (payload.question or parent.question).strip()
        done = (parent.report_generated_at or parent.updated_at).astimezone(timezone.utc).date().isoformat()
        claims = {c["id"]: c for c in parent.report.get("claims", [])}
        findings = [
            f"- {claims[i]['text']}"
            for i in parent.report.get("key_findings", [])
            if i in claims
        ]
        context = (
            f"<earlier_research completed=\"{done}\">\n"
            "These findings come from earlier research and must be re-checked, not assumed:\n"
            + "\n".join(findings)
            + "\n</earlier_research>"
        )[:_UPDATE_CONTEXT_CHARS]
        return await self._start(
            user_id,
            question=question,
            goal=f"{question}\n\n(Update of research from {done}: focus on new or changed evidence.)"[:4000],
            title=f"{parent.title} (update)"[:200],
            depth=payload.depth or parent.depth,
            project_id=parent.project_id,
            budget=payload.budget,
            require_plan_approval=payload.require_plan_approval,
            critic_model=payload.critic_model,
            parent=parent,
            update_context=context,
            request=request,
        )

    async def get(self, research_id: int, user_id: int) -> ResearchSession:
        research = await self._repo.get_owned(research_id, user_id)
        if research is None:
            raise NotFoundError("Research not found")
        return research

    async def get_with_run(self, research_id: int, user_id: int) -> tuple[ResearchSession, WorkflowRun | None]:
        research = await self.get(research_id, user_id)
        run = await WorkflowRepository(self._session).get_run(research.run_id) if research.run_id else None
        return research, run

    async def rename(self, research_id: int, user_id: int, title: str) -> ResearchSession:
        research = await self.get(research_id, user_id)
        research.title = title.strip()
        await self._session.flush()
        return research

    async def delete(self, research_id: int, user_id: int, request: Request | None = None) -> None:
        research, run = await self.get_with_run(research_id, user_id)
        if run is not None and run.status in LIVE_RUN_STATUSES:
            raise ConflictError("Cancel the research run before deleting it")
        await self._repo.delete(research)
        await AuditService(self._session).record(
            "research.delete",
            actor_user_id=user_id,
            resource_type="research",
            resource_id=research_id,
            details={},
            request=request,
        )

    async def export(
        self, research_id: int, user_id: int, fmt: str, request: Request | None = None
    ) -> tuple[bytes, str, str]:
        research = await self.get(research_id, user_id)
        if research.report_status != "ready" or not research.report:
            raise ConflictError("This research has no finished report to export")
        if fmt not in EXPORT_FORMATS:
            raise ConflictError("Unsupported export format")
        content = export_report(research.report, fmt)
        media_type, ext = EXPORT_FORMATS[fmt]
        await AuditService(self._session).record(
            "research.export",
            actor_user_id=user_id,
            resource_type="research",
            resource_id=research.id,
            details={"format": fmt},
            request=request,
        )
        return content, media_type, safe_filename(research.title, ext)

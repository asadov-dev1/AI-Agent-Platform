"""Evaluation suites and benchmark runs.

A suite is a fixed set of test cases. A run executes every case against
one agent + model and scores the answers; runs of the same suite are
directly comparable, which is what the leaderboard ranks. A run
snapshots the suite's cases, so editing a suite never rewrites what an
old run was measured against.
"""
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.model_router import ModelRouter
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.evaluations.models import EvaluationRun, EvaluationSuite
from app.repositories.evaluation_repository import EvaluationRepository
from app.repositories.job_repository import JobRepository
from app.services.agent_catalog_service import AgentCatalogService
from app.services.audit_service import AuditService
from app.services.quota_service import QuotaService

EVALUATION_RUN_JOB = "evaluation_run"
_MAX_SUITES_PER_USER = 50
_MAX_OPEN_RUNS_PER_USER = 3
_OPEN = ("queued", "running")


class EvaluationService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = EvaluationRepository(session)

    def _check_case_count(self, cases: list) -> None:
        if len(cases) > self._settings.evaluation_max_cases:
            raise ValidationAppError(
                f"A suite can have at most {self._settings.evaluation_max_cases} cases"
            )

    async def create_suite(self, owner_id: int, payload) -> EvaluationSuite:
        if await self._repo.count_suites(owner_id) >= _MAX_SUITES_PER_USER:
            raise ConflictError(f"You already have {_MAX_SUITES_PER_USER} evaluation suites")
        self._check_case_count(payload.cases)
        return await self._repo.add_suite(
            owner_id=owner_id,
            name=payload.name,
            description=payload.description,
            cases=[case.model_dump() for case in payload.cases],
        )

    async def get_suite(self, suite_id: int, owner_id: int) -> EvaluationSuite:
        suite = await self._repo.get_suite_owned(suite_id, owner_id)
        if suite is None:
            raise NotFoundError("Evaluation suite not found")
        return suite

    async def update_suite(self, suite_id: int, owner_id: int, payload) -> EvaluationSuite:
        suite = await self.get_suite(suite_id, owner_id)
        if payload.name is not None:
            suite.name = payload.name
        if payload.description is not None:
            suite.description = payload.description
        if payload.cases is not None:
            self._check_case_count(payload.cases)
            suite.cases = [case.model_dump() for case in payload.cases]
        await self._session.flush()
        return await self.get_suite(suite_id, owner_id)

    async def delete_suite(self, suite_id: int, owner_id: int) -> None:
        await self._repo.delete_suite(await self.get_suite(suite_id, owner_id))

    async def start_run(
        self,
        suite_id: int,
        user_id: int,
        *,
        agent_id: str,
        model: str | None,
        request: Request | None = None,
    ) -> EvaluationRun:
        suite = await self.get_suite(suite_id, user_id)
        if not await AgentCatalogService(self._session, self._settings).is_usable_agent_ref(
            agent_id, user_id
        ):
            raise ValidationAppError(f"Unknown agent id: {agent_id}")
        resolved_model = model or self._settings.model_for_medium_complexity
        if not ModelRouter(self._settings).is_allowed_model(resolved_model):
            raise ValidationAppError(f"Model not permitted: {resolved_model}")
        if await self._repo.count_open_runs(user_id) >= _MAX_OPEN_RUNS_PER_USER:
            raise ConflictError(
                f"You already have {_MAX_OPEN_RUNS_PER_USER} evaluation runs in progress"
            )
        await QuotaService(self._session, self._settings).ensure_within_quota(user_id)

        run = await self._repo.add_run(
            suite_id=suite.id,
            user_id=user_id,
            agent_id=agent_id,
            model=resolved_model,
            status="queued",
            cases=suite.cases,
            total_cases=len(suite.cases),
        )
        job = await JobRepository(self._session).enqueue(
            EVALUATION_RUN_JOB, {"run_id": run.id}, user_id
        )
        run.job_id = job.id
        await self._session.flush()
        await AuditService(self._session).record(
            "evaluation.run",
            actor_user_id=user_id,
            resource_type="evaluation_suite",
            resource_id=suite.id,
            details={"run_id": run.id, "agent_id": agent_id, "model": resolved_model},
            request=request,
        )
        return run

    async def get_run(self, run_id: int, user_id: int) -> EvaluationRun:
        run = await self._repo.get_run_owned(run_id, user_id)
        if run is None:
            raise NotFoundError("Evaluation run not found")
        return run

    async def cancel_run(self, run_id: int, user_id: int) -> EvaluationRun:
        run = await self.get_run(run_id, user_id)
        if not await self._repo.transition(
            run.id, "cancelled", expected=_OPEN, error="Cancelled by user"
        ):
            raise ConflictError("This run has already finished")
        if run.job_id is not None:
            await JobRepository(self._session).cancel(run.job_id)
        return await self.get_run(run_id, user_id)

    async def leaderboard(self, suite_id: int, user_id: int) -> list[dict]:
        """Best completed run per (agent, model) on this suite, ranked by
        score, then by lower average latency."""
        await self.get_suite(suite_id, user_id)
        best: dict[tuple[str, str], EvaluationRun] = {}
        for run in await self._repo.completed_runs(suite_id, user_id):
            best.setdefault((run.agent_id, run.model), run)  # ordered best-first
        ranked = sorted(
            best.values(),
            key=lambda r: (-float(r.score), r.avg_latency_ms if r.avg_latency_ms is not None else 10**9),
        )
        return [
            {
                "rank": index + 1,
                "agent_id": run.agent_id,
                "model": run.model,
                "run_id": run.id,
                "score": float(run.score),
                "passed_cases": run.passed_cases,
                "total_cases": run.total_cases,
                "avg_latency_ms": run.avg_latency_ms,
                "total_tokens": run.total_tokens,
                "cost_usd": run.cost_usd,
                "completed_at": run.completed_at,
            }
            for index, run in enumerate(ranked)
        ]

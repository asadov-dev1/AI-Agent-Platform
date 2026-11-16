"""Agent performance evaluation from real execution history.

Everything here is measured from the goal runs the platform actually
executed for the caller (step results, review outcomes, verification
verdicts, decisions, cost and timing) -- nothing is simulated or sampled
from a benchmark. Benchmarks with fixed cases remain the evaluation suites
(app/services/evaluation_service.py); this is the live counterpart: how
agents and models perform on the user's real work.

Metrics per agent / per model:
  completion_rate   completed steps / steps that ran (skipped excluded)
  review_pass_rate  reviewed steps whose FINAL verdict passed / reviewed steps
  revision_rate     revisions needed per reviewed step (lower is better)
  reliability       1 - (provider/tool failures / attempts), where a
                    re-delegation or retry counts as a failed attempt
  avg_latency_ms, avg_tokens
Run level: completion rate, verification pass rate (first-round), failure
causes, average cost and duration. All bounded: the most recent N runs in
the window.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.workflows.models import WorkflowRun

MAX_RUNS = 200
_FINISHED = ("completed", "failed", "cancelled")


def _rate(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


class _Bucket:
    def __init__(self) -> None:
        self.steps = self.completed = self.failed = 0
        self.reviewed = self.review_passed = self.revisions = 0
        self.redelegated_from = 0
        self.latency_total = self.latency_n = 0
        self.tokens = 0

    def add_step(self, step: dict) -> None:
        status = step.get("status")
        if status not in ("completed", "failed"):
            return
        self.steps += 1
        self.completed += status == "completed"
        self.failed += status == "failed"
        self.tokens += int(step.get("tokens") or 0)
        if step.get("latency_ms") is not None:
            self.latency_total += int(step["latency_ms"])
            self.latency_n += 1
        review = step.get("review") or {}
        if review.get("outcome") in ("passed", "rejected"):
            self.reviewed += 1
            self.review_passed += review["outcome"] == "passed"
            self.revisions += int(step.get("revisions") or 0)

    def view(self) -> dict:
        attempts = self.steps + self.redelegated_from
        return {
            "steps": self.steps,
            "completion_rate": _rate(self.completed, self.steps),
            "review_pass_rate": _rate(self.review_passed, self.reviewed),
            "revision_rate": round(self.revisions / self.reviewed, 3) if self.reviewed else None,
            "reliability": round(1 - (self.failed + self.redelegated_from) / attempts, 4) if attempts else None,
            "avg_latency_ms": round(self.latency_total / self.latency_n) if self.latency_n else None,
            "avg_tokens": round(self.tokens / self.steps) if self.steps else None,
        }


class AgentPerformanceService:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def _runs(self, user_id: int, days: int, project_id: int | None = None) -> list[WorkflowRun]:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        statement = select(WorkflowRun).where(
            WorkflowRun.user_id == user_id, WorkflowRun.trigger == "goal", WorkflowRun.created_at >= since
        )
        if project_id is not None:
            statement = statement.where(WorkflowRun.project_id == project_id)
        return list((await self._session.execute(statement.order_by(WorkflowRun.id.desc()).limit(MAX_RUNS))).scalars())

    async def model_quality(self, user_id: int, days: int = 30) -> dict[str, tuple[float, int]]:
        """{model: (review pass rate, reviewed steps)} for model routing."""
        out: dict[str, _Bucket] = {}
        for run in await self._runs(user_id, days):
            for step in run.step_results or []:
                if step.get("model"):
                    out.setdefault(step["model"], _Bucket()).add_step(step)
        return {m: (b.review_passed / b.reviewed, b.reviewed) for m, b in out.items() if b.reviewed}

    async def summary(self, user_id: int, days: int = 30, project_id: int | None = None) -> dict:
        runs = await self._runs(user_id, days, project_id)
        agents: dict[str, _Bucket] = {}
        models: dict[str, _Bucket] = {}
        causes: Counter[str] = Counter()
        finished = completed = 0
        verification_first = verification_pass = 0
        costs: list[Decimal] = []
        durations: list[float] = []
        tokens = fallbacks = 0
        for run in runs:
            if run.status in _FINISHED:
                finished += 1
                completed += run.status == "completed"
            tokens += int(run.total_tokens or 0)
            if run.status in ("completed", "failed"):
                costs.append(Decimal(run.cost_usd or "0"))
            if run.status == "completed" and run.started_at and run.completed_at:
                durations.append((run.completed_at - run.started_at).total_seconds())
            for step in run.step_results or []:
                agents.setdefault(step.get("agent_id") or "unknown", _Bucket()).add_step(step)
                models.setdefault(step.get("model") or "unknown", _Bucket()).add_step(step)
            seen_verification = False
            for d in run.decisions or []:
                kind = d.get("kind")
                if kind == "redelegation" and d.get("from_agent"):
                    agents.setdefault(d["from_agent"], _Bucket()).redelegated_from += 1
                elif kind == "model_fallback":
                    fallbacks += 1
                elif kind == "budget_stop":
                    causes["budget"] += 1
                elif kind == "step_failed":
                    causes["step_failed"] += 1
                elif kind == "plan_failed":
                    causes["planning"] += 1
                elif kind == "verification" and not seen_verification and d.get("outcome") in ("passed", "unmet", "failed"):
                    seen_verification = True
                    verification_first += 1
                    verification_pass += d["outcome"] == "passed"
                if kind == "verification" and d.get("outcome") == "failed":
                    causes["verification"] += 1
        return {
            "window_days": days,
            "runs": len(runs),
            "run_completion_rate": _rate(completed, finished),
            "verification_first_pass_rate": _rate(verification_pass, verification_first),
            "avg_cost_usd": f"{sum(costs, Decimal(0)) / len(costs):.6f}" if costs else None,
            "total_tokens": tokens,
            "avg_duration_seconds": round(sum(durations) / len(durations), 1) if durations else None,
            "model_fallbacks": fallbacks,
            "failure_causes": dict(causes),
            "agents": {k: v.view() for k, v in sorted(agents.items())},
            "models": {k: v.view() for k, v in sorted(models.items())},
        }

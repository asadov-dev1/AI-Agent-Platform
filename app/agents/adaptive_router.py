"""Adaptive model routing for autonomous steps.

Chooses among the models the operator already permits (ModelRouter's
allow-list -- a caller can never be routed to an unconfigured model) by
scoring each on four measurable axes:

* quality      -- measured review pass rate from the user's own run history
                  when there are enough samples, otherwise a prior: the
                  model configured for the task's complexity tier scores
                  highest.
* latency      -- the live per-process EWMA kept by model_health; unknown
                  latency is neutral, never a bonus.
* cost         -- configured MODEL_PRICING (unpriced = neutral, NOT free).
* availability -- a model whose circuit is open is excluded; a high recent
                  failure rate is penalised.

The weights depend on the task type (research/coding favour quality,
general work favours cost and latency). The result carries the reason and
the scores, so every routing choice can be recorded in the run's decision
log. Deterministic: same inputs, same choice. With a single permitted model
the router returns it without scoring.
"""
from dataclasses import dataclass, field

from app.agents.model_router import ModelRouter
from app.clients.llm.model_health import ModelHealthRegistry, model_health
from app.core.config import Settings
from app.schemas.task_analysis import ComplexityLevel

# (quality, latency, cost) weights per task type; availability gates, it
# is not traded off.
_PROFILES: dict[str, tuple[float, float, float]] = {
    "coding": (0.6, 0.2, 0.2),
    "research": (0.6, 0.15, 0.25),
    "writing": (0.45, 0.25, 0.3),
    "database": (0.55, 0.2, 0.25),
    "general": (0.3, 0.3, 0.4),
}
_MIN_QUALITY_SAMPLES = 5
_NEUTRAL = 0.5
_FAILURE_RATE_PENALTY = 1.5

_AGENT_TASK_TYPES = {
    "coder_agent": "coding",
    "research_agent": "research",
    "writer_agent": "writing",
    "database_agent": "database",
}


def task_type_for_agent(agent_id: str | None) -> str:
    return _AGENT_TASK_TYPES.get(agent_id or "", "general")


@dataclass(frozen=True)
class RouteDecision:
    model: str
    reason: str
    candidates: int
    scores: dict[str, float] = field(default_factory=dict)

    @property
    def routed(self) -> bool:
        return self.candidates > 1


def _normalise(values: dict[str, float | None]) -> dict[str, float]:
    """Lower raw value -> higher score in [0, 1]; unknown -> neutral."""
    known = {k: v for k, v in values.items() if v is not None}
    if not known:
        return {k: _NEUTRAL for k in values}
    low, high = min(known.values()), max(known.values())
    out = {}
    for key, value in values.items():
        if value is None:
            out[key] = _NEUTRAL
        elif high == low:
            out[key] = 1.0
        else:
            out[key] = 1.0 - (value - low) / (high - low)
    return out


class AdaptiveModelRouter:
    def __init__(
        self,
        settings: Settings,
        health: ModelHealthRegistry | None = None,
        measured_quality: dict[str, tuple[float, int]] | None = None,
    ):
        """measured_quality: {model: (pass_rate 0..1, samples)} from run history."""
        self._settings = settings
        self._base = ModelRouter(settings)
        self._health = health or model_health
        self._quality = measured_quality or {}

    def _models(self) -> list[str]:
        return sorted(self._base._allowed_models)  # the operator's allow-list

    def _cost_per_token(self, model: str) -> float | None:
        pricing = self._settings.model_pricing_for(model)
        if pricing is None:
            return None
        return float(pricing["input_per_token"] + pricing["output_per_token"])

    def _quality_score(self, model: str, tier_model: str) -> float:
        prior = 1.0 if model == tier_model else 0.6
        measured = self._quality.get(model)
        if measured is None or measured[1] < _MIN_QUALITY_SAMPLES:
            return prior
        rate, samples = measured
        weight = min(samples / (samples + _MIN_QUALITY_SAMPLES), 0.8)
        return (1 - weight) * prior + weight * rate

    def choose(
        self,
        *,
        task_type: str = "general",
        complexity: ComplexityLevel = ComplexityLevel.medium,
        exclude: frozenset[str] = frozenset(),
    ) -> RouteDecision:
        tier_model = self._base._by_complexity.get(complexity, self._base._default)
        threshold = self._settings.circuit_failure_threshold
        reset = self._settings.circuit_reset_timeout_seconds
        models = [m for m in self._models() if m not in exclude]
        available = [m for m in models if self._health.is_available(m, threshold, reset)]
        if not available:
            # Everything is excluded or open: degrade to the tier model and
            # let the client's own circuit handling fail fast / retry.
            return RouteDecision(tier_model, "no available model; using tier default", len(models))
        if len(available) == 1:
            only = available[0]
            reason = "only permitted model" if len(models) == 1 else "other models unavailable"
            return RouteDecision(only, reason, len(models))

        w_quality, w_latency, w_cost = _PROFILES.get(task_type, _PROFILES["general"])
        latency = _normalise({m: self._health.stats(m).latency_ms_ewma for m in available})
        cost = _normalise({m: self._cost_per_token(m) for m in available})
        scores: dict[str, float] = {}
        for model in available:
            score = (
                w_quality * self._quality_score(model, tier_model)
                + w_latency * latency[model]
                + w_cost * cost[model]
            )
            score -= _FAILURE_RATE_PENALTY * self._health.stats(model).failure_rate
            scores[model] = round(score, 4)
        # Highest score; ties resolve to the tier model, then by name.
        best = max(available, key=lambda m: (scores[m], m == tier_model, m))
        skipped = len(models) - len(available)
        reason = f"best {task_type} fit of {len(available)} models" + (
            f" ({skipped} unavailable)" if skipped else ""
        )
        return RouteDecision(best, reason, len(models), scores)

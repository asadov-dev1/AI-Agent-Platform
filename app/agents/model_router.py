"""Adaptive Model Router (Master Spec Sec. 17-19).

TaskAnalysis -> selected model string. Deterministic (complexity is
already a discrete, known value from the analyzer), not itself an LLM
call -- same reasoning as AgentSelector: no ambiguity here needs
resolving via another model call.

Explicitly NOT implemented here (would be speculative given only one
provider/model is configured): automatic failover between models,
historical-performance-based routing, or cost optimization across
multiple real model options. Those require either multiple genuinely
different models in production use or real usage data, neither of
which exists yet. What IS real: the seam that makes routing decisions
based on complexity actually take effect at execution time, via
configuration, with no code change needed once an operator has real
model tiers to route between.
"""
from app.core.config import Settings
from app.schemas.task_analysis import ComplexityLevel, TaskAnalysisResult


class ModelRouter:
    def __init__(self, settings: Settings):
        self._by_complexity = {
            ComplexityLevel.low: settings.model_for_low_complexity,
            ComplexityLevel.medium: settings.model_for_medium_complexity,
            ComplexityLevel.high: settings.model_for_high_complexity,
        }
        self._default = settings.openrouter_model
        extra = {m.strip() for m in settings.allowed_models_extra.split(",") if m.strip()}
        self._allowed_models = (
            set(self._by_complexity.values()) | {self._default} | extra | set(settings.groq_model_ids)
        )
        self._settings = settings

    @property
    def settings(self) -> Settings:
        return self._settings

    def catalog(self) -> list[dict]:
        """Every model a caller may select, with the routing tier(s) it
        serves, its configured price and its fallback chain. Pricing is
        None when the model is unpriced (usage is then recorded with
        cost 0 and pricing_status=unconfigured)."""
        entries = []
        for model_id in sorted(self._allowed_models):
            pricing = self._settings.model_pricing_for(model_id)
            entries.append(
                {
                    "model_id": model_id,
                    "provider": "groq" if model_id.startswith("groq/") else "openrouter",
                    "tiers": [
                        level.value
                        for level, tier_model in self._by_complexity.items()
                        if tier_model == model_id
                    ],
                    "is_default": model_id == self._default,
                    "input_per_token_usd": (
                        None if pricing is None else format(pricing["input_per_token"], "f")
                    ),
                    "output_per_token_usd": (
                        None if pricing is None else format(pricing["output_per_token"], "f")
                    ),
                    "fallbacks": self._settings.fallbacks_for(model_id),
                }
            )
        return entries

    def select(self, analysis: TaskAnalysisResult) -> str:
        return self._by_complexity.get(analysis.complexity, self._default)

    def is_allowed_model(self, model: str) -> bool:
        """Policy check for a MANUAL model override (Master Spec Sec.
        17). A manual override must name a model the operator has
        actually configured/permitted -- otherwise a client could
        route requests to an arbitrary, unbudgeted model string."""
        return model in self._allowed_models

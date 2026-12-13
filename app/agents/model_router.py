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


def _policy():
    """The super-admin model policy if it is valid against this process's
    configuration; otherwise None (environment configuration applies).
    An invalid stored policy is logged, never partially applied."""
    from app.services.platform_settings_service import cached_document, validate_model_policy

    document = cached_document()
    if document is None:
        return None
    return document.model_policy, validate_model_policy


def policy_stored() -> bool:
    """Cheap check (no I/O): has a super administrator set any model policy?"""
    loaded = _policy()
    if loaded is None:
        return False
    p = loaded[0]
    return p.allowed_models is not None or p.default_model is not None or p.fallback_models is not None


class ModelRouter:
    @staticmethod
    def configured_models(settings: Settings) -> set[str]:
        """Everything the environment configures, before the platform
        policy narrows it."""
        from app.services import provider_registry

        extra = {m.strip() for m in settings.allowed_models_extra.split(",") if m.strip()}
        extra |= provider_registry.all_model_ids()
        return {
            settings.model_for_low_complexity,
            settings.model_for_medium_complexity,
            settings.model_for_high_complexity,
            settings.openrouter_model,
            *extra,
            *settings.groq_model_ids,
        }

    def __init__(self, settings: Settings):
        self._by_complexity = {
            ComplexityLevel.low: settings.model_for_low_complexity,
            ComplexityLevel.medium: settings.model_for_medium_complexity,
            ComplexityLevel.high: settings.model_for_high_complexity,
        }
        self._default = settings.openrouter_model
        self._allowed_models = self.configured_models(settings)
        self._platform_fallbacks: list[str] | None = None
        self.policy_active = False
        loaded = _policy()
        if loaded is not None:
            policy, validate = loaded
            try:
                validate(policy, self._allowed_models, self._default)
            except Exception:  # noqa: BLE001 - stale policy vs. a changed environment
                from app.core.logging import get_logger

                get_logger(__name__).error("model_policy_invalid_ignored")
            else:
                self.policy_active = (
                    policy.allowed_models is not None
                    or policy.default_model is not None
                    or policy.fallback_models is not None
                )
                if policy.allowed_models is not None:
                    self._allowed_models = set(policy.allowed_models)
                if policy.default_model is not None:
                    self._default = policy.default_model
                self._platform_fallbacks = policy.fallback_models
                # A tier model the policy withdrew routes to the default.
                self._by_complexity = {
                    level: (model if model in self._allowed_models else self._default)
                    for level, model in self._by_complexity.items()
                }
        self._settings = settings

    @property
    def default_model(self) -> str:
        return self._default

    def fallbacks_for(self, model_id: str) -> list[str]:
        """Ordered fallbacks: the platform policy chain if set, else the
        environment's MODEL_FALLBACKS. With a policy active, only allowed
        models are kept; without one, the environment chain applies as
        configured (it is operator configuration, like the catalog)."""
        if not self.policy_active:
            return self._settings.fallbacks_for(model_id)
        chain = (
            self._platform_fallbacks
            if self._platform_fallbacks is not None
            else self._settings.fallbacks_for(model_id)
        )
        return [m for m in chain if m != model_id and m in self._allowed_models]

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
                    "provider": (
                        model_id.split("/")[1] if model_id.startswith("p/")
                        else "groq" if model_id.startswith("groq/") else "openrouter"
                    ),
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
                    "fallbacks": self.fallbacks_for(model_id),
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

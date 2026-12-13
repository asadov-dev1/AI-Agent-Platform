"""Provider Management: provider/model overview and per-user preferences.

Builds on what already exists -- ModelRouter (the server-side allow-list
and catalog), the provider circuit breakers in OpenRouterClient and the
per-model health registry -- and adds only the user's stored choices.

Precedence wherever a model is chosen (chat, agents, Goal Runs,
workflows): an explicit model in the request/step > project default >
custom agent's pinned model > the user's default here > automatic
routing. Every stored value is re-checked against the allow-list when
used; a withdrawn model is silently ignored, never sent to a provider.

Nothing returned here contains a key, base URL or other secret: a
provider is described only by id, display name and whether it is
configured.
"""
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.model_router import ModelRouter
from app.clients.llm.model_health import model_health
from app.core.circuit_breaker import get_breaker
from app.core.config import Settings
from app.core.exceptions import ValidationAppError
from app.domain.providers.models import UserModelPreference

MAX_FALLBACK_MODELS = 5

_PROVIDERS = (("openrouter", "OpenRouter"), ("groq", "Groq"))


def provider_of(model_id: str) -> str:
    if model_id.startswith("p/"):
        return model_id.split("/")[1]
    return "groq" if model_id.startswith("groq/") else "openrouter"


@dataclass(frozen=True)
class EffectivePreferences:
    default_model: str | None
    # None: use the platform chain (settings.model_fallbacks).
    fallback_models: list[str] | None


async def load_effective_preferences(
    session: AsyncSession, settings: Settings, user_id: int | None
) -> EffectivePreferences:
    """The user's stored preferences, filtered by the current allow-list."""
    # Refresh the platform model policy (cached, TTL-bound) so workers
    # apply the super-admin allow-list without a restart.
    from app.services.platform_settings_service import get_settings_document

    try:
        await get_settings_document(session)
    except Exception:  # noqa: BLE001 - environment configuration still applies
        pass
    if user_id is None:
        return EffectivePreferences(None, None)
    row = await session.get(UserModelPreference, user_id)
    if row is None:
        return EffectivePreferences(None, None)
    router = ModelRouter(settings)
    default = row.default_model if row.default_model and router.is_allowed_model(row.default_model) else None
    chain = None
    if row.fallback_models is not None:
        chain = [m for m in row.fallback_models if isinstance(m, str) and router.is_allowed_model(m)]
    return EffectivePreferences(default, chain)


class ProviderSettingsService:
    def __init__(self, session: AsyncSession, settings: Settings):
        self._session = session
        self._settings = settings
        self._router = ModelRouter(settings)

    def _configured(self, provider: str) -> bool:
        from app.services import provider_registry

        if provider_registry.get(provider) is not None:
            return True
        if provider == "groq":
            return bool(self._settings.groq_api_key)
        return bool(self._settings.openrouter_api_key)

    def overview(self) -> dict:
        threshold = self._settings.circuit_failure_threshold
        reset = self._settings.circuit_reset_timeout_seconds
        catalog = self._router.catalog()
        health = {h["model"]: h for h in model_health.snapshot()}
        models = []
        for entry in catalog:
            model_id = entry["model_id"]
            stats = health.get(model_id)
            state = model_health.breaker(model_id, threshold, reset).state
            models.append(
                {
                    **entry,
                    "circuit_state": state,
                    "available": self._configured(entry["provider"]) and state != "open",
                    "calls": stats["calls"] if stats else 0,
                    "failure_rate": stats["failure_rate"] if stats else 0.0,
                    "latency_ms": stats["latency_ms"] if stats else None,
                    "last_error": stats["last_error"] if stats else None,
                }
            )
        providers = []
        from app.services import provider_registry

        entries = [(pid, name, pid) for pid, name in _PROVIDERS]
        entries += [(p.slug, p.display_name, f"p:{p.slug}") for p in provider_registry.providers()]
        for provider_id, name, breaker_key in entries:
            configured = self._configured(provider_id)
            snap = get_breaker(breaker_key, threshold, reset).snapshot()
            providers.append(
                {
                    "provider_id": provider_id,
                    "display_name": name,
                    "configured": configured,
                    "circuit_state": snap["state"],
                    "consecutive_failures": snap["consecutive_failures"],
                    "available": configured and snap["state"] != "open",
                    "model_count": sum(1 for m in models if m["provider"] == provider_id),
                }
            )
        return {
            "providers": providers,
            "models": models,
            "platform_default_model": self._router.default_model,
            "platform_fallbacks": self._router.fallbacks_for(self._router.default_model),
        }

    async def get_preferences(self, user_id: int) -> dict:
        row = await self._session.get(UserModelPreference, user_id)
        effective = await load_effective_preferences(self._session, self._settings, user_id)
        stored_default = row.default_model if row else None
        stored_chain = list(row.fallback_models) if row and row.fallback_models is not None else None
        withdrawn = sorted(
            {m for m in [stored_default, *(stored_chain or [])] if m and not self._router.is_allowed_model(m)}
        )
        return {
            "default_model": stored_default,
            "fallback_models": stored_chain,
            "effective_default_model": effective.default_model,
            "effective_fallback_models": effective.fallback_models,
            "withdrawn_models": withdrawn,
        }

    async def update_preferences(
        self, user_id: int, default_model: str | None, fallback_models: list[str] | None
    ) -> dict:
        if default_model is not None and not self._router.is_allowed_model(default_model):
            raise ValidationAppError(f"Model not permitted: {default_model}")
        if fallback_models is not None:
            if len(fallback_models) > MAX_FALLBACK_MODELS:
                raise ValidationAppError(f"At most {MAX_FALLBACK_MODELS} fallback models are allowed")
            if len(set(fallback_models)) != len(fallback_models):
                raise ValidationAppError("Fallback models must not repeat")
            for model in fallback_models:
                if not self._router.is_allowed_model(model):
                    raise ValidationAppError(f"Model not permitted: {model}")
        row = await self._session.get(UserModelPreference, user_id)
        if row is None:
            row = UserModelPreference(user_id=user_id)
            self._session.add(row)
        row.default_model = default_model
        row.fallback_models = None if fallback_models is None else list(fallback_models)
        await self._session.flush()
        return await self.get_preferences(user_id)

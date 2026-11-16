"""Model fallback and per-model usage accounting.

Wraps any LLMClient. A call that fails with a provider error, timeout or
rate limit is retried on the next model of the configured fallback chain
(settings.model_fallbacks). If every candidate fails, the LAST error is
raised unchanged, so the caller's existing retry policy (Celery retry on
timeout / rate limit, terminal failure on other provider errors) keeps
working exactly as it does without fallback.

The wrapper also records how many tokens each model actually consumed.
A response produced by a fallback model must be costed at that model's
price, not at the price of the model that was originally selected.
"""
from collections.abc import Awaitable, Callable

from app.clients.llm.base import ChatMessage, LLMClient, LLMToolResponse, LLMUsage
from app.core.config import Settings
from app.core.exceptions import ProviderError
from app.core.logging import get_logger

logger = get_logger(__name__)

FallbackListener = Callable[[str, str, str], Awaitable[None]]


class FallbackLLMClient:
    """LLMClient with ordered model fallback.

    One instance is created per execution, so ``usage_by_model`` is that
    execution's complete per-model token breakdown.
    """

    def __init__(
        self,
        inner: LLMClient,
        settings: Settings,
        on_fallback: FallbackListener | None = None,
    ):
        self._inner = inner
        self._settings = settings
        self._default_model = settings.openrouter_model
        self._on_fallback = on_fallback
        self.usage_by_model: dict[str, LLMUsage] = {}
        self.fallback_count = 0

    def _candidates(self, model: str | None) -> list[str]:
        primary = model or self._default_model
        return [primary, *self._settings.fallbacks_for(primary)]

    def _record(self, model: str, usage: LLMUsage) -> None:
        total = self.usage_by_model.setdefault(model, LLMUsage())
        total.input_tokens += usage.input_tokens
        total.output_tokens += usage.output_tokens
        total.total_tokens += usage.total_tokens

    async def _run(self, model: str | None, call):
        candidates = self._candidates(model)
        last_error: ProviderError | None = None
        for index, candidate in enumerate(candidates):
            try:
                result, usage = await call(candidate)
            except ProviderError as exc:
                last_error = exc
                if index + 1 < len(candidates):
                    next_model = candidates[index + 1]
                    self.fallback_count += 1
                    logger.warning(
                        "llm_model_fallback",
                        extra={
                            "failed_model": candidate,
                            "next_model": next_model,
                            "error_code": exc.error_code,
                        },
                    )
                    if self._on_fallback is not None:
                        await self._on_fallback(candidate, next_model, exc.error_code)
                continue
            self._record(candidate, usage)
            return result, usage
        assert last_error is not None  # candidates is never empty
        raise last_error

    async def complete(
        self,
        messages: list[ChatMessage],
        temperature: float | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> tuple[str, LLMUsage]:
        # Forward only what the caller actually set, so the wrapped
        # client sees exactly the call it would have seen without us.
        options: dict = {}
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens is not None:
            options["max_tokens"] = max_tokens
        return await self._run(
            model,
            lambda candidate: self._inner.complete(messages, model=candidate, **options),
        )

    async def complete_with_tools(
        self,
        messages: list[ChatMessage],
        tools: list[dict],
        temperature: float | None = None,
        model: str | None = None,
    ) -> tuple[LLMToolResponse, LLMUsage]:
        options: dict = {}
        if temperature is not None:
            options["temperature"] = temperature
        return await self._run(
            model,
            lambda candidate: self._inner.complete_with_tools(
                messages, tools=tools, model=candidate, **options
            ),
        )

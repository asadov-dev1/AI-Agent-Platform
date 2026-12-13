"""Model fallback and per-model usage accounting.

Wraps any LLMClient. A call that fails with a provider error, timeout or
rate limit is retried on the next model of the configured fallback chain
(settings.model_fallbacks). If every candidate fails, the LAST error is
raised unchanged, so the caller's existing retry policy (Celery retry on
timeout / rate limit, terminal failure on other provider errors) keeps
working exactly as it does without fallback.

Each candidate is guarded by its own circuit (app/clients/llm/model_health.py):
a model whose circuit is open is skipped without a call (graceful
degradation to the next candidate); only when EVERY candidate is open does
the call fail fast with ProviderCircuitOpenError, which every retry policy
already treats as transient. Latency and failures feed model routing.

The wrapper also records how many tokens each model actually consumed.
A response produced by a fallback model must be costed at that model's
price, not at the price of the model that was originally selected.
"""
import time
from collections.abc import Awaitable, Callable

from app.clients.llm.base import ChatMessage, LLMClient, LLMToolResponse, LLMUsage, TextStream
from app.clients.llm.exceptions import ProviderCircuitOpenError
from app.clients.llm.model_health import model_health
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
        fallback_override: list[str] | None = None,
    ):
        self._inner = inner
        self._settings = settings
        self._default_model = settings.openrouter_model
        self._on_fallback = on_fallback
        # The user's own ordered chain (Provider Management), already
        # filtered by the allow-list; None keeps the platform chain.
        self._fallback_override = fallback_override
        self.usage_by_model: dict[str, LLMUsage] = {}
        self.fallback_count = 0

    # Streams whenever the wrapped client can; otherwise ``on_text`` is
    # dropped and the call is the defined non-streaming fallback.
    supports_streaming = True

    def _stream_option(self, on_text: TextStream | None) -> dict:
        if on_text is None or not getattr(self._inner, "supports_streaming", False):
            return {}
        # Each candidate model's attempt calls on_text.begin() itself, so
        # text streamed by a model that then failed is superseded by the
        # next candidate's segment rather than mixed with it.
        return {"on_text": on_text}

    def _candidates(self, model: str | None) -> list[str]:
        from app.agents.model_router import ModelRouter, policy_stored

        primary = model or self._default_model
        router = ModelRouter(self._settings) if policy_stored() else None
        if router is None or not router.policy_active:
            # No super-admin policy stored: the environment configuration
            # applies exactly as before (callers validate overrides).
            if self._fallback_override is not None:
                return [primary, *(m for m in self._fallback_override if m != primary)]
            return [primary, *self._settings.fallbacks_for(primary)]
        if not router.is_allowed_model(primary):
            # Withdrawn by the platform policy after it was chosen (e.g. a
            # queued message): never sent to a provider; use the default.
            primary = router.default_model
        if self._fallback_override is not None:
            # Re-checked against the current platform allow-list.
            return [primary, *(m for m in self._fallback_override if m != primary and router.is_allowed_model(m))]
        return [primary, *router.fallbacks_for(primary)]

    def _record(self, model: str, usage: LLMUsage) -> None:
        total = self.usage_by_model.setdefault(model, LLMUsage())
        total.input_tokens += usage.input_tokens
        total.output_tokens += usage.output_tokens
        total.total_tokens += usage.total_tokens

    async def _run(self, model: str | None, call):
        candidates = self._candidates(model)
        threshold = self._settings.circuit_failure_threshold
        reset = self._settings.circuit_reset_timeout_seconds
        last_error: ProviderError | None = None
        for index, candidate in enumerate(candidates):
            has_next = index + 1 < len(candidates)
            if not model_health.acquire(candidate, threshold, reset):
                last_error = last_error or ProviderCircuitOpenError(
                    f"Model {candidate} is temporarily unavailable"
                )
                if has_next:
                    await self._notify_fallback(candidate, candidates[index + 1], "model_circuit_open")
                continue
            started = time.perf_counter()
            try:
                result, usage = await call(candidate)
            except ProviderError as exc:
                last_error = exc
                model_health.record_failure(candidate, exc)
                if has_next:
                    await self._notify_fallback(candidate, candidates[index + 1], exc.error_code)
                continue
            model_health.record_success(candidate, (time.perf_counter() - started) * 1000)
            self._record(candidate, usage)
            return result, usage
        assert last_error is not None  # candidates is never empty
        raise last_error

    async def _notify_fallback(self, failed: str, next_model: str, code: str) -> None:
        self.fallback_count += 1
        logger.warning(
            "llm_model_fallback",
            extra={"failed_model": failed, "next_model": next_model, "error_code": code},
        )
        if self._on_fallback is not None:
            await self._on_fallback(failed, next_model, code)

    async def complete(
        self,
        messages: list[ChatMessage],
        temperature: float | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        on_text: TextStream | None = None,
    ) -> tuple[str, LLMUsage]:
        # Forward only what the caller actually set, so the wrapped
        # client sees exactly the call it would have seen without us.
        options: dict = self._stream_option(on_text)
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
        on_text: TextStream | None = None,
    ) -> tuple[LLMToolResponse, LLMUsage]:
        options: dict = self._stream_option(on_text)
        if temperature is not None:
            options["temperature"] = temperature
        return await self._run(
            model,
            lambda candidate: self._inner.complete_with_tools(
                messages, tools=tools, model=candidate, **options
            ),
        )

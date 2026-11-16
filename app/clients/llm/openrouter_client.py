import asyncio
import json
import time

import httpx

from app.clients.llm.base import ChatMessage, LLMToolResponse, LLMUsage, ToolCall
from app.clients.llm.exceptions import (
    ProviderCircuitOpenError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.core.config import Settings
from app.core.circuit_breaker import CircuitOpenError, get_breaker
from app.core.logging import get_logger
from app.core.metrics import PROVIDER_LATENCY, PROVIDER_REQUESTS
from app.core.tracing import inject_headers

logger = get_logger(__name__)


class OpenRouterClient:
    """LLMClient implementation backed by OpenRouter's chat completions API."""

    def __init__(self, settings: Settings, total_timeout_seconds: float | None = None):
        """total_timeout_seconds: overrides the configured total deadline
        for every call made through this instance (the Task Analyzer runs
        inside an HTTP request and uses a tighter one)."""
        self._api_key = settings.openrouter_api_key
        self._model = settings.openrouter_model
        self._base_url = settings.openrouter_base_url
        self._timeout = settings.llm_request_timeout_seconds
        self._breaker = get_breaker(
            "openrouter", settings.circuit_failure_threshold, settings.circuit_reset_timeout_seconds
        )
        self._total_timeout = (
            total_timeout_seconds
            if total_timeout_seconds is not None
            else settings.llm_request_total_timeout_seconds
        )

    async def _call(self, payload: dict) -> dict:
        """Breaker + metrics around one provider call. Only failures that say
        the PROVIDER is unhealthy (timeout, network, 5xx, malformed) trip the
        circuit; 429 and 4xx are about the request/quota, not provider health."""
        try:
            self._breaker.before_call()
        except CircuitOpenError as exc:
            PROVIDER_REQUESTS.labels("openrouter", "circuit_open").inc()
            raise ProviderCircuitOpenError(
                f"LLM provider is temporarily unavailable (retry in {int(exc.retry_after) + 1}s)"
            ) from exc
        started = time.perf_counter()
        try:
            data = await self._post(payload)
        except ProviderRateLimitError:
            self._breaker.record_success()  # reachable and answering
            PROVIDER_REQUESTS.labels("openrouter", "rate_limited").inc()
            raise
        except ProviderError as exc:
            status = getattr(exc, "upstream_status", None)
            if status is not None and 400 <= status < 500:
                self._breaker.record_success()
                PROVIDER_REQUESTS.labels("openrouter", "client_error").inc()
            else:
                self._breaker.record_failure()
                PROVIDER_REQUESTS.labels(
                    "openrouter", "timeout" if isinstance(exc, ProviderTimeoutError) else "error"
                ).inc()
            raise
        finally:
            PROVIDER_LATENCY.labels("openrouter").observe(time.perf_counter() - started)
        self._breaker.record_success()
        PROVIDER_REQUESTS.labels("openrouter", "ok").inc()
        return data

    async def _post(self, payload: dict) -> dict:
        # Two distinct bounds. ``self._timeout`` is httpx's PER-OPERATION
        # timeout (connect / each read / each write): a provider that keeps
        # trickling bytes resets it on every chunk and can hold the request
        # open forever. ``self._total_timeout`` is the wall-clock deadline
        # for the whole request. On expiry ``asyncio.timeout`` cancels this
        # task at its pending socket await; the cancellation unwinds through
        # ``async with httpx.AsyncClient``, which closes the connection --
        # the underlying operation is genuinely stopped, not abandoned.
        try:
            async with asyncio.timeout(self._total_timeout):
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.post(
                        self._base_url,
                        headers=inject_headers({"Authorization": f"Bearer {self._api_key}"}),
                        json=payload,
                    )
        except TimeoutError as exc:
            logger.warning(
                "openrouter_total_deadline_exceeded",
                extra={"deadline_seconds": self._total_timeout},
            )
            raise ProviderTimeoutError(
                "LLM provider request exceeded its total deadline"
            ) from exc
        except httpx.TimeoutException as exc:
            logger.warning("openrouter_timeout")
            raise ProviderTimeoutError("LLM provider request timed out") from exc
        except httpx.HTTPError as exc:
            logger.warning("openrouter_network_error", exc_info=True)
            raise ProviderError("LLM provider network error") from exc

        if response.status_code == 429:
            raise ProviderRateLimitError("LLM provider rate limit exceeded")

        if response.status_code >= 400:
            logger.warning("openrouter_error_status", extra={"status": response.status_code})
            error = ProviderError(f"LLM provider returned status {response.status_code}")
            error.upstream_status = response.status_code
            raise error

        try:
            return response.json()
        except ValueError as exc:
            raise ProviderError("LLM provider returned a malformed response") from exc

    def _extract_usage(self, data: dict) -> LLMUsage:
        """Extract token usage from provider response.

        OpenRouter returns usage in the top-level ``usage`` key:
        {"prompt_tokens": ..., "completion_tokens": ..., "total_tokens": ...}.
        Returns zeroed LLMUsage if no usage data is present.
        """
        usage = data.get("usage")
        if not usage:
            return LLMUsage()
        extracted = LLMUsage(
            input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
        )
        # Observability: real provider-reported token usage per call
        # (cost visibility independent of the usage_records table).
        logger.info(
            "llm_token_usage",
            extra={
                "prompt_tokens": extracted.input_tokens,
                "completion_tokens": extracted.output_tokens,
                "total_tokens": extracted.total_tokens,
            },
        )
        return extracted

    async def complete(
        self,
        messages: list[ChatMessage],
        temperature: float | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> tuple[str, LLMUsage]:
        resolved_model = model or self._model
        payload = {"model": resolved_model, "messages": messages}
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        data = await self._call(payload)
        usage = self._extract_usage(data)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("LLM provider returned a malformed response") from exc
        if not isinstance(content, str):
            # e.g. null content when a reasoning model spends its whole
            # max_tokens budget before emitting an answer. The contract is
            # "returns text"; callers must never receive None.
            raise ProviderError("LLM provider returned a response without text content")
        return content, usage

    async def complete_with_tools(
        self,
        messages: list[ChatMessage],
        tools: list[dict],
        temperature: float | None = None,
        model: str | None = None,
    ) -> tuple[LLMToolResponse, LLMUsage]:
        resolved_model = model or self._model
        payload = {"model": resolved_model, "messages": messages, "tools": tools}
        if temperature is not None:
            payload["temperature"] = temperature

        data = await self._call(payload)
        usage = self._extract_usage(data)
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError) as exc:
            raise ProviderError("LLM provider returned a malformed response") from exc

        raw_tool_calls = message.get("tool_calls") or []
        if not raw_tool_calls:
            return LLMToolResponse(content=message.get("content") or ""), usage

        tool_calls = []
        for call in raw_tool_calls:
            try:
                arguments = json.loads(call["function"]["arguments"] or "{}")
            except (KeyError, ValueError) as exc:
                raise ProviderError(
                    "LLM provider returned a malformed tool call"
                ) from exc
            tool_calls.append(
                ToolCall(
                    id=call.get("id", ""),
                    tool_id=call["function"]["name"],
                    arguments=arguments,
                )
            )
        return LLMToolResponse(tool_calls=tool_calls), usage

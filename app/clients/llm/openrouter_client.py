import asyncio
import json
import time

import httpx

from app.clients.llm.base import ChatMessage, LLMToolResponse, LLMUsage, TextStream, ToolCall
from app.clients.llm.exceptions import (
    ProviderCircuitOpenError,
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.core.config import Settings
from app.core.circuit_breaker import CircuitOpenError, get_breaker
from app.core.logging import get_logger
from app.core.metrics import PROVIDER_LATENCY, PROVIDER_REQUESTS, PROVIDER_TTFT
from app.core.tracing import inject_headers

logger = get_logger(__name__)

# Upper bound on one assembled streaming answer (text plus tool-call
# argument fragments). A non-streaming response is bounded by the
# provider's max_tokens; a stream is bounded here as well, so a provider
# that never stops cannot grow worker memory without limit.
_MAX_STREAM_CHARS = 2_000_000


class _StreamAssembler:
    """Rebuilds a chat-completions response from OpenAI-compatible SSE
    chunks, in the exact shape of a non-streaming response body, so
    complete()/complete_with_tools() parse both the same way."""

    def __init__(self) -> None:
        self.text: list[str] = []
        self.text_chars = 0
        self.tool_calls: dict[int, dict] = {}
        self.usage: dict | None = None
        self.finished = False

    def add(self, chunk: dict) -> str:
        """Folds one parsed chunk in; returns its answer-text fragment."""
        if not isinstance(chunk, dict):
            raise ProviderError("LLM provider returned a malformed stream chunk")
        if chunk.get("error"):
            # OpenRouter reports a failure that happens after the 200
            # status line (upstream error mid-generation) as a chunk.
            error = ProviderError("LLM provider reported an error during streaming")
            code = chunk["error"].get("code") if isinstance(chunk["error"], dict) else None
            if isinstance(code, int):
                error.upstream_status = code
                if code == 429:
                    raise ProviderRateLimitError("LLM provider rate limit exceeded")
            raise error
        if isinstance(chunk.get("usage"), dict):
            self.usage = chunk["usage"]
        choices = chunk.get("choices") or []
        if not choices:
            return ""
        choice = choices[0]
        if not isinstance(choice, dict):
            raise ProviderError("LLM provider returned a malformed stream chunk")
        if choice.get("finish_reason"):
            self.finished = True
        delta = choice.get("delta") or {}
        if not isinstance(delta, dict):
            raise ProviderError("LLM provider returned a malformed stream chunk")
        for fragment in delta.get("tool_calls") or []:
            self._add_tool_fragment(fragment)
        content = delta.get("content")
        if not isinstance(content, str) or not content:
            return ""
        self.text.append(content)
        self.text_chars += len(content)
        if self.text_chars > _MAX_STREAM_CHARS:
            raise ProviderError("LLM provider stream exceeded the size limit")
        return content

    def _add_tool_fragment(self, fragment) -> None:
        if not isinstance(fragment, dict):
            raise ProviderError("LLM provider returned a malformed tool call")
        index = fragment.get("index", 0)
        if not isinstance(index, int) or not 0 <= index < 64:
            raise ProviderError("LLM provider returned a malformed tool call")
        call = self.tool_calls.setdefault(
            index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
        )
        if isinstance(fragment.get("id"), str) and fragment["id"]:
            call["id"] = fragment["id"]
        function = fragment.get("function") or {}
        if isinstance(function.get("name"), str):
            call["function"]["name"] += function["name"]
        if isinstance(function.get("arguments"), str):
            call["function"]["arguments"] += function["arguments"]
            if len(call["function"]["arguments"]) > _MAX_STREAM_CHARS:
                raise ProviderError("LLM provider stream exceeded the size limit")

    def response(self) -> dict:
        message: dict = {"role": "assistant", "content": "".join(self.text) if self.text else None}
        if self.tool_calls:
            message["tool_calls"] = [self.tool_calls[i] for i in sorted(self.tool_calls)]
        data: dict = {"choices": [{"message": message}]}
        if self.usage is not None:
            data["usage"] = self.usage
        return data


class OpenRouterClient:
    """LLMClient implementation backed by OpenRouter's chat completions API."""

    # Accepts ``on_text`` (see LLMClient in app/clients/llm/base.py).
    supports_streaming = True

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

    async def _call(self, payload: dict, on_text: TextStream | None = None) -> dict:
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
            if on_text is None:
                data = await self._post(payload)
            else:
                data = await self._stream(payload, on_text)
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
        except Exception:
            # Not a provider failure: in a streaming call, an exception
            # raised by the caller's TextStream, which is only invoked
            # after the provider answered 200. Count the provider as
            # healthy so a half-open probe is not left unresolved.
            if on_text is not None:
                self._breaker.record_success()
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

    async def _stream(self, payload: dict, on_text: TextStream) -> dict:
        """One streaming (``stream: true``) request; the second and last
        HTTP exit point besides _post, with the same two time bounds,
        error mapping and status handling.

        Answer text is handed to ``on_text`` as each SSE chunk arrives;
        the assembled response is returned in non-streaming shape.
        ``stream_options.include_usage`` asks for the token usage chunk
        that ends the stream, so accounting is unchanged. Exceptions from
        ``on_text`` (e.g. the worker learning its execution was
        cancelled) are not provider failures and propagate unchanged.
        """
        body = {**payload, "stream": True, "stream_options": {"include_usage": True}}
        assembler = _StreamAssembler()
        started = time.perf_counter()
        first_text = True
        deadline = asyncio.timeout(self._total_timeout)
        try:
            async with deadline:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    async with client.stream(
                        "POST",
                        self._base_url,
                        headers=inject_headers({"Authorization": f"Bearer {self._api_key}"}),
                        json=body,
                    ) as response:
                        if response.status_code == 429:
                            raise ProviderRateLimitError("LLM provider rate limit exceeded")
                        if response.status_code >= 400:
                            logger.warning(
                                "openrouter_error_status", extra={"status": response.status_code}
                            )
                            error = ProviderError(
                                f"LLM provider returned status {response.status_code}"
                            )
                            error.upstream_status = response.status_code
                            raise error
                        await on_text.begin()
                        done = False
                        async for line in response.aiter_lines():
                            # SSE: comments (":" keep-alives OpenRouter sends
                            # while a model is queued) and blank separators
                            # carry nothing.
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                done = True
                                break
                            try:
                                chunk = json.loads(data)
                            except ValueError as exc:
                                raise ProviderError(
                                    "LLM provider returned a malformed stream chunk"
                                ) from exc
                            text = assembler.add(chunk)
                            if text:
                                if first_text:
                                    first_text = False
                                    PROVIDER_TTFT.labels("openrouter").observe(
                                        time.perf_counter() - started
                                    )
                                await on_text.delta(text)
        except TimeoutError as exc:
            if not deadline.expired():
                raise  # not our deadline: e.g. raised by on_text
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

        if not (done or assembler.finished):
            # The connection closed cleanly but before the provider said
            # it was finished: the answer may be truncated.
            raise ProviderError("LLM provider stream ended before completion")
        await on_text.end()
        return assembler.response()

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
        on_text: TextStream | None = None,
    ) -> tuple[str, LLMUsage]:
        resolved_model = model or self._model
        payload = {"model": resolved_model, "messages": messages}
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        data = await self._call(payload, on_text)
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
        on_text: TextStream | None = None,
    ) -> tuple[LLMToolResponse, LLMUsage]:
        resolved_model = model or self._model
        payload = {"model": resolved_model, "messages": messages, "tools": tools}
        if temperature is not None:
            payload["temperature"] = temperature

        data = await self._call(payload, on_text)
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

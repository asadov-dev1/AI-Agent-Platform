"""OpenRouterClient's streaming wire path (``_stream``) and the streaming
contract of FallbackLLMClient / BaseAgent.

``httpx.AsyncClient`` is replaced by a MockTransport-backed client, so no
network connection is made; this module is allow-listed for the
``real_openrouter_post`` opt-out in tests/llm_provider_guard.py.
"""
import asyncio
import json
from unittest.mock import patch

import httpx
import pytest

from app.agents.base_agent import BaseAgent
from app.clients.llm.base import LLMToolResponse, LLMUsage
from app.clients.llm.exceptions import ProviderError, ProviderRateLimitError, ProviderTimeoutError
from app.clients.llm.fallback_client import FallbackLLMClient
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.circuit_breaker import get_breaker
from app.core.config import get_settings

pytestmark = [pytest.mark.asyncio, pytest.mark.real_openrouter_post]

MESSAGES = [{"role": "user", "content": "hi"}]


class Recorder:
    def __init__(self):
        self.log: list = []

    async def begin(self):
        self.log.append("begin")

    async def delta(self, text):
        self.log.append(text)

    async def end(self):
        self.log.append("end")


def _sse(*chunks, done=True) -> bytes:
    lines = [": OPENROUTER PROCESSING\n\n"]
    lines += [f"data: {json.dumps(c)}\n\n" for c in chunks]
    if done:
        lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


def _text_chunk(text, finish=None):
    return {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish}]}


USAGE_CHUNK = {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}}


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _serving(body: bytes, status=200, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx.Response(status, content=body, headers={"content-type": "text/event-stream"})

    return _client(handler)


async def test_text_is_delivered_incrementally_while_the_response_is_still_open():
    """The second chunk is only produced after the first one reached the
    TextStream. A client that buffered the whole response before
    delivering (i.e. simulated streaming) would deadlock here."""
    first_seen = asyncio.Event()

    async def body():
        yield f"data: {json.dumps(_text_chunk('Hel'))}\n\n".encode()
        await asyncio.wait_for(first_seen.wait(), timeout=2)
        yield f"data: {json.dumps(_text_chunk('lo', 'stop'))}\n\n".encode()
        yield f"data: {json.dumps(USAGE_CHUNK)}\n\ndata: [DONE]\n\n".encode()

    class Signalling(Recorder):
        async def delta(self, text):
            await super().delta(text)
            first_seen.set()

    sink = Signalling()
    client = _client(lambda request: httpx.Response(200, content=body()))
    with patch("httpx.AsyncClient", return_value=client):
        text, usage = await OpenRouterClient(get_settings()).complete(MESSAGES, on_text=sink)

    assert sink.log == ["begin", "Hel", "lo", "end"]
    assert text == "Hello"
    assert usage == LLMUsage(input_tokens=7, output_tokens=3, total_tokens=10)


async def test_request_asks_for_a_stream_with_usage():
    seen = []
    with patch("httpx.AsyncClient", return_value=_serving(_sse(_text_chunk("ok", "stop")), seen=seen)):
        await OpenRouterClient(get_settings()).complete(MESSAGES, on_text=Recorder())
    assert seen[0]["stream"] is True
    assert seen[0]["stream_options"] == {"include_usage": True}


async def test_tool_call_fragments_are_assembled_and_never_streamed_as_text():
    chunks = [
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": "call_1", "function": {"name": "calcu", "arguments": '{"expr'}}]}}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"name": "lator", "arguments": 'ession": "6*7"}'}}]}}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        USAGE_CHUNK,
    ]
    sink = Recorder()
    with patch("httpx.AsyncClient", return_value=_serving(_sse(*chunks))):
        response, usage = await OpenRouterClient(get_settings()).complete_with_tools(
            MESSAGES, tools=[{"type": "function"}], on_text=sink
        )
    assert sink.log == ["begin", "end"]
    assert response.content == ""
    assert [(c.id, c.tool_id, c.arguments) for c in response.tool_calls] == [
        ("call_1", "calculator", {"expression": "6*7"})
    ]
    assert usage.total_tokens == 10


async def test_error_chunk_mid_stream_raises_provider_error_without_end():
    sink = Recorder()
    body = _sse(_text_chunk("par"), {"error": {"code": 502, "message": "upstream died"}}, done=False)
    with patch("httpx.AsyncClient", return_value=_serving(body)):
        with pytest.raises(ProviderError) as info:
            await OpenRouterClient(get_settings()).complete(MESSAGES, on_text=sink)
    assert info.value.upstream_status == 502
    assert sink.log == ["begin", "par"]


async def test_rate_limit_status_maps_to_rate_limit_error():
    with patch("httpx.AsyncClient", return_value=_serving(b"", status=429)):
        with pytest.raises(ProviderRateLimitError):
            await OpenRouterClient(get_settings()).complete(MESSAGES, on_text=Recorder())


async def test_error_status_is_a_provider_error_before_any_text():
    sink = Recorder()
    with patch("httpx.AsyncClient", return_value=_serving(b'{"error": "x"}', status=503)):
        with pytest.raises(ProviderError) as info:
            await OpenRouterClient(get_settings()).complete(MESSAGES, on_text=sink)
    assert info.value.upstream_status == 503
    assert sink.log == []


async def test_stream_that_ends_before_completion_is_a_provider_error():
    sink = Recorder()
    with patch("httpx.AsyncClient", return_value=_serving(_sse(_text_chunk("trunc"), done=False))):
        with pytest.raises(ProviderError, match="before completion"):
            await OpenRouterClient(get_settings()).complete(MESSAGES, on_text=sink)
    assert "end" not in sink.log


async def test_malformed_chunk_is_a_provider_error():
    body = b"data: {not json\n\n"
    with patch("httpx.AsyncClient", return_value=_serving(body)):
        with pytest.raises(ProviderError, match="malformed"):
            await OpenRouterClient(get_settings()).complete(MESSAGES, on_text=Recorder())


async def test_total_deadline_bounds_a_trickling_stream():
    async def body():
        while True:
            yield b": keep-alive\n\n"
            await asyncio.sleep(0.02)

    client = _client(lambda request: httpx.Response(200, content=body()))
    with patch("httpx.AsyncClient", return_value=client):
        with pytest.raises(ProviderTimeoutError):
            await OpenRouterClient(get_settings(), total_timeout_seconds=0.2).complete(
                MESSAGES, on_text=Recorder()
            )


async def test_text_stream_exception_propagates_unchanged_and_is_not_a_provider_failure():
    class Stop(Exception):
        pass

    class Failing(Recorder):
        async def delta(self, text):
            raise Stop()

    settings = get_settings()
    with patch("httpx.AsyncClient", return_value=_serving(_sse(_text_chunk("x", "stop")))):
        with pytest.raises(Stop):
            await OpenRouterClient(settings).complete(MESSAGES, on_text=Failing())
    breaker = get_breaker(
        "openrouter", settings.circuit_failure_threshold, settings.circuit_reset_timeout_seconds
    )
    assert breaker._failures == 0


async def test_without_on_text_the_request_is_not_streamed():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "whole"}}]})

    with patch("httpx.AsyncClient", return_value=_client(handler)):
        text, _ = await OpenRouterClient(get_settings()).complete(MESSAGES)
    assert text == "whole" and "stream" not in seen[0]


# --- FallbackLLMClient / BaseAgent contract ---------------------------------


class NonStreamingClient:
    """A provider client without streaming support (no supports_streaming)."""

    def __init__(self):
        self.kwargs = []

    async def complete(self, messages, temperature=None, model=None, max_tokens=None):
        self.kwargs.append(model)
        return "plain", LLMUsage()

    async def complete_with_tools(self, messages, tools, temperature=None, model=None):
        self.kwargs.append(model)
        return LLMToolResponse(content="plain"), LLMUsage()


async def test_non_streaming_provider_is_called_without_on_text():
    inner = NonStreamingClient()
    client = FallbackLLMClient(inner, get_settings())
    sink = Recorder()
    text, _ = await client.complete(MESSAGES, on_text=sink)
    assert text == "plain" and sink.log == []


async def test_each_fallback_candidate_streams_its_own_segment(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "model_fallbacks", json.dumps({"a/model": ["b/model"]}))

    class Streaming:
        supports_streaming = True

        async def complete(self, messages, temperature=None, model=None, max_tokens=None, on_text=None):
            await on_text.begin()
            if model == "a/model":
                await on_text.delta("partial")
                raise ProviderError("down")
            await on_text.delta("full")
            await on_text.end()
            return "full", LLMUsage(total_tokens=1)

    sink = Recorder()
    text, _ = await FallbackLLMClient(Streaming(), settings).complete(
        MESSAGES, model="a/model", on_text=sink
    )
    assert text == "full"
    assert sink.log == ["begin", "partial", "begin", "full", "end"]


async def test_agent_streams_only_with_a_streaming_capable_client():
    inner = NonStreamingClient()
    agent = BaseAgent(inner, reply_stream=Recorder())
    text, _ = await agent.respond(MESSAGES)  # must not pass on_text to a non-streaming client
    assert text == "plain"


# --- Groq provider dispatch ------------------------------------------------

def _groq_settings():
    return get_settings().model_copy(update={"groq_api_key": "gsk-test-key"})


async def test_groq_model_goes_to_groq_with_groq_key_and_bare_model():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "hi"}}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
        })

    settings = _groq_settings()
    with patch("httpx.AsyncClient", return_value=_client(handler)):
        text, usage = await OpenRouterClient(settings).complete(
            MESSAGES, model="groq/llama-3.3-70b-versatile"
        )
    assert text == "hi" and usage.total_tokens == 3
    assert seen["url"] == settings.groq_base_url
    assert seen["auth"] == "Bearer gsk-test-key"
    assert seen["body"]["model"] == "llama-3.3-70b-versatile"


async def test_groq_streaming_reads_x_groq_usage():
    chunks = [
        _text_chunk("he"),
        {"choices": [{"index": 0, "delta": {"content": "y"}, "finish_reason": "stop"}],
         "x_groq": {"usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6}}},
    ]
    sink = Recorder()
    with patch("httpx.AsyncClient", return_value=_client(lambda r: httpx.Response(200, content=_sse(*chunks)))):
        text, usage = await OpenRouterClient(_groq_settings()).complete(
            MESSAGES, model="groq/llama-3.1-8b-instant", on_text=sink
        )
    assert text == "hey" and usage.total_tokens == 6
    assert sink.log == ["begin", "he", "y", "end"]


async def test_groq_model_without_key_is_a_client_error_and_never_sent():
    def handler(request):  # pragma: no cover - must not be called
        raise AssertionError("request sent")

    settings = get_settings().model_copy(update={"groq_api_key": ""})
    with patch("httpx.AsyncClient", return_value=_client(handler)):
        with pytest.raises(ProviderError) as info:
            await OpenRouterClient(settings).complete(MESSAGES, model="groq/llama-3.1-8b-instant")
    assert info.value.upstream_status == 400


def test_groq_models_selectable_only_with_key():
    from app.agents.model_router import ModelRouter

    with_key = ModelRouter(_groq_settings())
    assert with_key.is_allowed_model("groq/llama-3.3-70b-versatile")
    entry = next(e for e in with_key.catalog() if e["model_id"] == "groq/llama-3.3-70b-versatile")
    assert entry["provider"] == "groq" and entry["input_per_token_usd"] is None
    without = ModelRouter(get_settings().model_copy(update={"groq_api_key": ""}))
    assert not without.is_allowed_model("groq/llama-3.3-70b-versatile")

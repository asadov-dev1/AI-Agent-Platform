import asyncio
import json
import logging
import time
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.clients.llm.exceptions import (
    ProviderError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import get_settings
from app.clients.llm.base import LLMUsage

# These tests exercise the real ``OpenRouterClient._post`` (response
# parsing and usage logging) with ``httpx.AsyncClient`` replaced by a
# MockTransport-backed client, so no network connection is made. They
# therefore opt out of the suite-wide provider guard; the opt-out is
# allow-listed for this module only (tests/llm_provider_guard.py).
pytestmark = [pytest.mark.asyncio, pytest.mark.real_openrouter_post]


def _client_returning(json_body: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=json_body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_complete_logs_real_token_usage_from_provider_response(caplog):
    settings = get_settings()
    response_body = {
        "choices": [{"message": {"role": "assistant", "content": "hi"}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
    }

    client = OpenRouterClient(settings)
    with patch("httpx.AsyncClient", return_value=_client_returning(response_body)):
        with caplog.at_level(logging.INFO, logger="app.clients.llm.openrouter_client"):
            text, usage = await client.complete([{"role": "user", "content": "hello"}])

    assert text == "hi"
    assert usage == LLMUsage(input_tokens=12, output_tokens=4, total_tokens=16)
    usage_records = [r for r in caplog.records if r.getMessage() == "llm_token_usage"]
    assert len(usage_records) == 1
    assert usage_records[0].prompt_tokens == 12
    assert usage_records[0].completion_tokens == 4
    assert usage_records[0].total_tokens == 16


async def test_complete_does_not_fail_when_usage_field_absent():
    """Some responses may omit usage -- must not break completion."""
    settings = get_settings()
    response_body = {"choices": [{"message": {"role": "assistant", "content": "hi"}}]}

    client = OpenRouterClient(settings)
    with patch("httpx.AsyncClient", return_value=_client_returning(response_body)):
        text, usage = await client.complete([{"role": "user", "content": "hello"}])

    assert text == "hi"
    assert usage == LLMUsage()


# --- Total request deadline (app/clients/llm/openrouter_client.py::_post) ---


class _TricklingServer:
    """A real local TCP server that answers with valid HTTP headers and
    then drips one body byte every ``interval`` seconds, forever. Each
    byte resets httpx's per-read timeout, which is exactly the provider
    behaviour a per-operation timeout cannot bound."""

    def __init__(self, interval: float = 0.05):
        self._interval = interval
        self.connections_opened = 0
        self.client_disconnected = asyncio.Event()
        self._server: asyncio.AbstractServer | None = None

    async def _handle(self, reader, writer):
        self.connections_opened += 1
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(
                b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                b"transfer-encoding: chunked\r\n\r\n"
            )
            await writer.drain()
            while True:
                writer.write(b"1\r\n \r\n")  # one whitespace byte per chunk
                await writer.drain()
                if reader.at_eof():
                    break
                await asyncio.sleep(self._interval)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self.client_disconnected.set()
            writer.close()

    async def __aenter__(self):
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}/chat/completions"
        return self

    async def __aexit__(self, *exc_info):
        self._server.close()
        await self._server.wait_closed()


def _settings_for(url: str, *, per_operation: float, total: float):
    return get_settings().model_copy(
        update={
            "openrouter_base_url": url,
            "openrouter_api_key": "test-key-not-real",
            "llm_request_timeout_seconds": per_operation,
            "llm_request_total_timeout_seconds": total,
        }
    )


async def test_total_deadline_stops_a_trickling_provider_and_closes_the_connection():
    """The per-operation timeout (5s) never fires because a byte arrives
    every 50ms. The total deadline (0.5s) must end the call as
    ProviderTimeoutError AND actually close the socket -- not merely stop
    waiting while the request lives on."""
    async with _TricklingServer() as server:
        client = OpenRouterClient(
            _settings_for(server.url, per_operation=5.0, total=0.5)
        )
        started = time.monotonic()
        with pytest.raises(ProviderTimeoutError) as excinfo:
            await client.complete([{"role": "user", "content": "hello"}])
        elapsed = time.monotonic() - started

        assert 0.4 <= elapsed < 3.0, elapsed
        assert "total deadline" in str(excinfo.value)
        assert server.connections_opened == 1
        # The server sees the client hang up: the operation was stopped.
        await asyncio.wait_for(server.client_disconnected.wait(), timeout=2.0)


async def test_per_instance_total_deadline_override_is_used():
    """TaskAnalyzer's client is built with a tighter deadline than the
    configured default; the override must win."""
    async with _TricklingServer() as server:
        client = OpenRouterClient(
            _settings_for(server.url, per_operation=5.0, total=60.0),
            total_timeout_seconds=0.3,
        )
        started = time.monotonic()
        with pytest.raises(ProviderTimeoutError):
            await client.complete_with_tools(
                [{"role": "user", "content": "hello"}], tools=[]
            )
        assert time.monotonic() - started < 3.0


async def test_per_operation_timeout_still_maps_to_provider_timeout_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no bytes", request=request)

    client = OpenRouterClient(get_settings())
    stub = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with patch("httpx.AsyncClient", return_value=stub):
        with pytest.raises(ProviderTimeoutError) as excinfo:
            await client.complete([{"role": "user", "content": "hello"}])
    assert "total deadline" not in str(excinfo.value)


async def test_external_cancellation_is_not_reported_as_a_provider_timeout():
    """Only the client's own deadline becomes ProviderTimeoutError. A
    cancellation from outside (e.g. the worker's execution deadline) must
    propagate as cancellation so the outer bound is honoured."""
    async with _TricklingServer() as server:
        client = OpenRouterClient(
            _settings_for(server.url, per_operation=5.0, total=60.0)
        )
        task = asyncio.ensure_future(
            client.complete([{"role": "user", "content": "hello"}])
        )
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(server.client_disconnected.wait(), timeout=2.0)


async def test_complete_sends_max_tokens_only_when_requested():
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "ok"}}]}
        )

    client = OpenRouterClient(get_settings())
    for kwargs in ({"max_tokens": 123}, {}):
        stub = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch("httpx.AsyncClient", return_value=stub):
            await client.complete([{"role": "user", "content": "hi"}], **kwargs)

    assert sent[0]["max_tokens"] == 123
    assert "max_tokens" not in sent[1]


async def test_complete_rejects_a_response_with_null_content():
    """Observed live: a reasoning model that exhausts max_tokens returns
    content=null with finish_reason=length. That must surface as a
    ProviderError, never as None handed to the caller."""
    body = {
        "choices": [{"message": {"content": None}, "finish_reason": "length"}],
        "usage": {"prompt_tokens": 63, "completion_tokens": 300, "total_tokens": 363},
    }
    client = OpenRouterClient(get_settings())
    with patch("httpx.AsyncClient", return_value=_client_returning(body)):
        with pytest.raises(ProviderError):
            await client.complete([{"role": "user", "content": "hi"}], max_tokens=300)


# --- Total deadline: lifecycle coverage beyond the trickling-body case ---


class _ScriptedServer:
    """A real local TCP server. Each connection waits ``delay`` seconds
    after receiving the request, then answers with ``status`` and
    ``body``. ``delay=None`` means it never answers at all (the deadline
    must fire while the client is still waiting for response headers)."""

    def __init__(self, *, delay: float | None, status: int = 200, body: bytes = b"{}"):
        self._delay = delay
        self._status = status
        self._body = body
        self.connections_opened = 0
        self.client_disconnected = asyncio.Event()
        self._server: asyncio.AbstractServer | None = None

    async def _handle(self, reader, writer):
        self.connections_opened += 1
        try:
            await reader.readuntil(b"\r\n\r\n")
            if self._delay is None:
                await reader.read()  # returns only when the client hangs up
                return
            await asyncio.sleep(self._delay)
            writer.write(
                f"HTTP/1.1 {self._status} X\r\ncontent-type: application/json\r\n"
                f"content-length: {len(self._body)}\r\nconnection: close\r\n\r\n".encode()
                + self._body
            )
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self.client_disconnected.set()
            writer.close()

    async def __aenter__(self):
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}/chat/completions"
        return self

    async def __aexit__(self, *exc_info):
        self._server.close()
        await self._server.wait_closed()


async def test_request_completing_within_the_total_deadline_succeeds():
    """A slow-but-in-time response over a real socket is returned
    normally, and the expired-later deadline does not leak out of
    ``_post``: nothing fires after the call has returned."""
    body = json.dumps(
        {
            "choices": [{"message": {"role": "assistant", "content": "done"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        }
    ).encode()
    async with _ScriptedServer(delay=0.2, body=body) as server:
        client = OpenRouterClient(
            _settings_for(server.url, per_operation=5.0, total=0.6)
        )
        text, usage = await client.complete([{"role": "user", "content": "hello"}])

        assert text == "done"
        assert usage == LLMUsage(input_tokens=3, output_tokens=1, total_tokens=4)
        assert server.connections_opened == 1
        # Outlive the deadline: a leaked timer would cancel this task here.
        await asyncio.sleep(0.6)


async def test_total_deadline_fires_while_waiting_for_response_headers():
    """The provider accepts the request and then says nothing. The total
    deadline (0.3s) ends the call long before the per-operation timeout
    (5s) would, and the connection is closed."""
    async with _ScriptedServer(delay=None) as server:
        client = OpenRouterClient(
            _settings_for(server.url, per_operation=5.0, total=0.3)
        )
        started = time.monotonic()
        with pytest.raises(ProviderTimeoutError) as excinfo:
            await client.complete([{"role": "user", "content": "hello"}])
        elapsed = time.monotonic() - started

        assert 0.25 <= elapsed < 2.0, elapsed
        assert "total deadline" in str(excinfo.value)
        assert server.connections_opened == 1
        await asyncio.wait_for(server.client_disconnected.wait(), timeout=2.0)


@pytest.mark.parametrize(
    ("status", "expected"),
    [(500, ProviderError), (503, ProviderError), (429, ProviderRateLimitError)],
)
async def test_post_makes_exactly_one_attempt_so_the_deadline_cannot_be_reset(
    status, expected
):
    """``_post`` has no internal retry or backoff: a retryable-looking
    failure is raised after a single attempt. This pins the invariant the
    total deadline relies on -- one call, one attempt, one deadline. If
    in-client retries are ever added, this test fails and the retry loop
    must be placed inside the single ``asyncio.timeout`` scope."""
    async with _ScriptedServer(delay=0.0, status=status) as server:
        client = OpenRouterClient(
            _settings_for(server.url, per_operation=5.0, total=1.0)
        )
        started = time.monotonic()
        with pytest.raises(expected):
            await client.complete([{"role": "user", "content": "hello"}])

        assert server.connections_opened == 1
        assert time.monotonic() - started < 1.0


async def test_cancellation_while_waiting_for_headers_propagates_and_closes():
    """External cancellation before any response byte arrives propagates
    as CancelledError (never ProviderTimeoutError) and closes the socket."""
    async with _ScriptedServer(delay=None) as server:
        client = OpenRouterClient(
            _settings_for(server.url, per_operation=5.0, total=60.0)
        )
        task = asyncio.ensure_future(
            client.complete([{"role": "user", "content": "hello"}])
        )
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
        await asyncio.wait_for(server.client_disconnected.wait(), timeout=2.0)

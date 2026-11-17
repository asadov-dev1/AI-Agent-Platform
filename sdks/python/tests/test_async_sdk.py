import asyncio

import httpx
import pytest

from aiagent_platform import AsyncClient, AuthenticationError, ConnectionFailed, RateLimitError


def make(handler, **kw):
    return AsyncClient("aap_test_key", base_url="http://api.test", transport=httpx.MockTransport(handler), **kw)


def run(coro):
    return asyncio.run(coro)


def test_bearer_and_models():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(200, json=[{"id": 7, "title": "t", "project_id": None, "created_at": "x"}])

    async def go():
        async with make(handler) as c:
            return await c.conversations.list(limit=5)

    assert run(go())[0].id == 7 and seen["auth"] == "Bearer aap_test_key"


def test_error_mapping_and_no_retry_on_post_5xx():
    calls = []

    def handler(request):
        calls.append(request.method)
        return httpx.Response(503, json={"error": "down"}) if request.method == "POST" else \
            httpx.Response(401, json={"error": "bad_key", "message": "no"})

    async def go():
        c = make(handler)
        with pytest.raises(AuthenticationError):
            await c.agents.list()
        with pytest.raises(Exception):
            await c.conversations.send(1, "hi")
        await c.aclose()

    run(go())
    assert calls.count("POST") == 1  # non-idempotent 5xx is never retried


def test_429_retried_with_retry_after(monkeypatch):
    sleeps, n = [], {"i": 0}

    async def fake_sleep(s):
        sleeps.append(s)
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    def handler(request):
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(429, json={"error": "rate_limited"}, headers={"Retry-After": "2"})
        return httpx.Response(200, json=[])

    async def go():
        return await make(handler).agents.list()

    assert run(go()) == [] and 2.0 <= sleeps[0] <= 2.3


def test_429_exhausts_retries():
    async def go():
        c = make(lambda r: httpx.Response(429, json={"error": "rate_limited"}, headers={"Retry-After": "0"}),
                 max_retries=0)
        with pytest.raises(RateLimitError):
            await c.agents.list()
    run(go())


def test_connection_error_wrapped():
    def handler(request):
        raise httpx.ConnectError("nope")

    async def go():
        with pytest.raises(ConnectionFailed):
            await make(handler, max_retries=0).agents.list()
    run(go())


def test_upload_sends_idempotency_key_and_bytes():
    seen = {}

    def handler(request):
        seen["key"] = request.headers.get("idempotency-key")
        seen["body"] = request.read()
        return httpx.Response(201, json={"id": 3, "project_id": 1, "filename": "a.txt", "content_type": "text/plain",
                                          "size_bytes": 5, "status": "ready", "created_at": "x"})

    async def go():
        return await make(handler).files.upload(1, b"hello", filename="a.txt", idempotency_key="k" * 20)

    f = run(go())
    assert f.id == 3 and seen["key"] == "k" * 20 and b"hello" in seen["body"]


def test_sse_stream_parses_events():
    body = b"event: stream_ready\ndata: {}\n\n: ping\n\nevent: message_update\nid: 5\ndata: {\"id\": 9}\n\n"

    async def go():
        c = make(lambda r: httpx.Response(200, content=body, headers={"content-type": "text/event-stream"}))
        return [e async for e in c.conversations.stream(1)]

    events = run(go())
    assert [e.event for e in events] == ["stream_ready", "message_update"]
    assert events[1].data == {"id": 9} and events[1].id == "5"


def test_chat_stream_sends_after_subscribing_and_stops_at_its_reply():
    body = (b"event: stream_ready\ndata: {}\n\n"
            b"event: message_update\ndata: {\"id\": 41, \"status\": \"completed\"}\n\n"
            b"event: message_update\ndata: {\"id\": 42, \"status\": \"running\"}\n\n"
            b"event: message_update\ndata: {\"id\": 42, \"status\": \"completed\"}\n\n"
            b"event: message_update\ndata: {\"id\": 99, \"status\": \"completed\"}\n\n")
    order = []

    def handler(request):
        if request.method == "GET":
            order.append("subscribe")
            return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
        order.append("send")
        return httpx.Response(202, json={"id": 42, "conversation_id": 1, "role": "assistant", "content": "",
                                          "status": "pending", "created_at": "2026-01-01T00:00:00Z"})

    async def go():
        c = make(handler)
        return [e async for e in c.conversations.chat_stream(1, "hi")]

    events = run(go())
    assert order == ["subscribe", "send"]
    assert [e.data.get("id") for e in events][-1] == 42 and len(events) == 4


def test_send_and_runs_forward_idempotency_key():
    seen = []

    def handler(request):
        seen.append((request.url.path, request.headers.get("Idempotency-Key")))
        if request.url.path.endswith("/messages"):
            return httpx.Response(202, json={"id": 1, "conversation_id": 1, "role": "assistant", "content": "",
                                              "status": "pending", "created_at": "2026-01-01T00:00:00Z"})
        return httpx.Response(202, json={"id": 2, "workflow_id": 3, "status": "queued", "input": "",
                                          "created_at": "2026-01-01T00:00:00Z"})

    async def go():
        c = make(handler)
        await c.conversations.send(1, "hi", idempotency_key="k" * 20)
        await c.conversations.send(1, "hi")
        try:
            await c.workflows.run(3, "x", idempotency_key="r" * 20)
            await c.workflows.run_goal("do it", idempotency_key="g" * 20)
        except Exception:
            pass

    run(go())
    assert seen[0][1] == "k" * 20 and seen[1][1] is None
    assert ("/api/v1/workflows/3/runs", "r" * 20) in seen
    assert ("/api/v1/workflow-runs/goal", "g" * 20) in seen

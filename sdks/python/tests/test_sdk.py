import io
import json
import time

import httpx
import pytest

from aiagent_platform import (
    AuthenticationError, Client, ConnectionFailed, PermissionDeniedError, RateLimitError,
    ServerError, ValidationError, construct_event, verify_signature, WebhookVerificationError,
)
from aiagent_platform.webhooks import compute_signature


def make(handler, **kw):
    return Client("aap_test_key", base_url="http://api.test", transport=httpx.MockTransport(handler), **kw)


def test_sends_bearer_and_parses_models():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        return httpx.Response(200, json=[{"id": 1, "title": "t", "project_id": None,
                                          "created_at": "x", "future_field": 1}])

    convs = make(handler).conversations.list(limit=5)
    assert seen["auth"] == "Bearer aap_test_key" and convs[0].id == 1


def test_requires_key(monkeypatch):
    monkeypatch.delenv("AIAGENT_API_KEY", raising=False)
    with pytest.raises(ValueError):
        Client()


@pytest.mark.parametrize("status,exc", [(401, AuthenticationError), (403, PermissionDeniedError),
                                        (422, ValidationError), (500, ServerError)])
def test_error_mapping(status, exc):
    c = make(lambda r: httpx.Response(status, json={"error": "code_x", "message": "boom"},
                                      headers={"X-Request-ID": "rid"}), max_retries=0)
    with pytest.raises(exc) as info:
        c.agents.list()
    assert info.value.code == "code_x" and info.value.message == "boom" and info.value.request_id == "rid"


def test_rate_limit_is_retried_honoring_retry_after(monkeypatch):
    sleeps, calls = [], []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, json={"error": "rate_limited", "message": "slow"}, headers={"Retry-After": "3"})
        return httpx.Response(200, json=[])

    assert make(handler).agents.list() == []
    assert len(calls) == 2 and 3 <= sleeps[0] < 3.5


def test_rate_limit_surfaces_after_retries(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    c = make(lambda r: httpx.Response(429, json={"error": "rate_limited", "message": "x"}, headers={"Retry-After": "1"}),
             max_retries=1)
    with pytest.raises(RateLimitError) as info:
        c.agents.list()
    assert info.value.retry_after == 1.0


def test_post_not_retried_on_5xx(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, json={"error": "x", "message": "down"})

    with pytest.raises(ServerError):
        make(handler).conversations.create("t")
    assert len(calls) == 1  # a POST may already have run: never replayed on 5xx


def test_connection_failure_wrapped():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(ConnectionFailed):
        make(handler, max_retries=0).agents.list()


def test_send_wait_flow(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)
    polls = []

    def handler(request):
        if request.method == "POST":
            body = json.loads(request.content)
            assert body == {"content": "hi", "preferred_agent_id": "coder"}
            return httpx.Response(202, json={"id": 7, "role": "assistant", "content": "", "status": "pending", "created_at": "x"})
        polls.append(request.url.params["after_id"])
        status = "completed" if len(polls) > 1 else "pending"
        return httpx.Response(200, json=[{"id": 7, "role": "assistant", "content": "done", "status": status, "created_at": "x"}])

    reply = make(handler).conversations.chat(1, "hi", agent_id="coder")
    assert reply.content == "done" and polls == ["6", "6"]


def test_sse_stream_parsing():
    sse = (": keepalive\n\nid: 1:1\nevent: stream_ready\ndata: {\"ok\": true}\n\n"
           "event: message_update\ndata: {\"id\": 7,\ndata: \"status\": \"completed\"}\n\n").replace(
        'data: {"id": 7,\ndata: "status"', 'data: {"id": 7, "status"')
    seen = {}

    def handler(request):
        seen["accept"] = request.headers["accept"]
        seen["cursor"] = request.url.params.get("cursor")
        return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})

    events = list(make(handler).conversations.stream(1, cursor="3:4"))
    assert seen == {"accept": "text/event-stream", "cursor": "3:4"}
    assert [e.event for e in events] == ["stream_ready", "message_update"]
    assert events[0].id == "1:1" and events[1].data["status"] == "completed"


def test_stream_error_status_raises():
    with pytest.raises(PermissionDeniedError):
        list(make(lambda r: httpx.Response(403, json={"error": "authorization_error", "message": "no"}))
             .conversations.stream(1))


def test_upload_sends_multipart_and_idempotency_key(tmp_path):
    f = tmp_path / "a.txt"
    f.write_bytes(b"hello")
    seen = {}

    def handler(request):
        seen["key"] = request.headers.get("idempotency-key")
        seen["multipart"] = request.headers["content-type"].startswith("multipart/form-data")
        seen["has_body"] = b"hello" in request.content
        return httpx.Response(201, json={"id": 3, "project_id": 1, "filename": "a.txt", "content_type": "text/plain",
                                         "size_bytes": 5, "status": "pending", "created_at": "x"})

    out = make(handler).files.upload(1, f, idempotency_key="k" * 20)
    assert out.id == 3 and seen == {"key": "k" * 20, "multipart": True, "has_body": True}
    out2 = make(handler).files.upload(1, io.BytesIO(b"hello"), filename="b.txt")
    assert out2.filename == "a.txt"


def test_none_params_are_dropped():
    seen = {}

    def handler(request):
        seen["q"] = dict(request.url.params)
        return httpx.Response(200, json=[])

    make(handler).conversations.list(limit=3)
    assert seen["q"] == {"limit": "3"}


def test_webhook_verification():
    secret, body = "whsec_x", b'{"id":"evt_1"}'
    ts = int(time.time())
    header = f"t={ts},v1={compute_signature(secret, ts, body)}"
    assert verify_signature(secret, header, body)
    assert not verify_signature("other", header, body)
    assert not verify_signature(secret, header, body + b" ")
    assert not verify_signature(secret, "garbage", body)
    stale = f"t={ts - 4000},v1={compute_signature(secret, ts - 4000, body)}"
    assert not verify_signature(secret, stale, body)
    assert construct_event(secret, header, body) == {"id": "evt_1"}
    with pytest.raises(WebhookVerificationError):
        construct_event(secret, stale, body)

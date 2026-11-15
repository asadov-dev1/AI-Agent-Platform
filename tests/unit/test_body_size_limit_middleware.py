"""ASGI-level tests for BodySizeLimitMiddleware.

These drive the middleware directly with hand-built ASGI messages so
chunk boundaries are exact and "the downstream app was / was not
reached" is directly observable. End-to-end behavior through the real
application stack (request ID, security headers, real routes) is
covered in tests/api/test_body_size_limit.py.
"""
import json

import pytest

from app.api.middleware.body_size_limit import BodySizeLimitMiddleware

pytestmark = pytest.mark.asyncio

LIMIT = 10
EXPECTED_413 = {"error": "payload_too_large", "message": "Request body too large"}


def _scope(*content_lengths: bytes, scope_type: str = "http") -> dict:
    return {
        "type": scope_type,
        "method": "POST",
        "path": "/echo",
        "headers": [(b"content-length", value) for value in content_lengths],
    }


def _body_messages(chunks: list[bytes]) -> list[dict]:
    if not chunks:
        return [{"type": "http.request", "body": b"", "more_body": False}]
    last = len(chunks) - 1
    return [
        {"type": "http.request", "body": chunk, "more_body": i < last}
        for i, chunk in enumerate(chunks)
    ]


class _Wire:
    """The client side of the connection: feeds body messages in,
    records everything the application sends out."""

    def __init__(self, chunks: list[bytes]):
        self._pending = iter(_body_messages(chunks))
        self.sent: list[dict] = []

    async def receive(self) -> dict:
        return next(self._pending, {"type": "http.disconnect"})

    async def send(self, message: dict) -> None:
        self.sent.append(message)

    @property
    def status(self) -> int | None:
        starts = [m for m in self.sent if m["type"] == "http.response.start"]
        return starts[0]["status"] if starts else None

    @property
    def headers(self) -> dict[str, str]:
        starts = [m for m in self.sent if m["type"] == "http.response.start"]
        return {k.decode().lower(): v.decode() for k, v in starts[0]["headers"]}

    @property
    def json_body(self) -> dict:
        return json.loads(b"".join(m.get("body", b"") for m in self.sent if m["type"] == "http.response.body"))


class _SpyApp:
    """Downstream application: reads the whole body, then answers 200.

    Like FastAPI's body parsing it fails if the client disconnects
    mid-body -- which is how the middleware's rejection looks from the
    application's point of view."""

    def __init__(self):
        self.called = False
        self.received_messages: list[dict] = []
        self.completed = False

    async def __call__(self, scope, receive, send):
        self.called = True
        while True:
            message = await receive()
            self.received_messages.append(message)
            if message["type"] == "http.disconnect":
                raise RuntimeError("client disconnected")
            if not message.get("more_body", False):
                break
        self.completed = True
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    @property
    def body_bytes_received(self) -> int:
        return sum(len(m.get("body", b"")) for m in self.received_messages if m["type"] == "http.request")


async def _call(chunks, *content_lengths, app=None):
    spy = app or _SpyApp()
    middleware = BodySizeLimitMiddleware(spy, max_bytes=LIMIT)
    wire = _Wire(chunks)
    await middleware(_scope(*content_lengths), wire.receive, wire.send)
    return spy, wire


async def test_declared_content_length_over_limit_is_rejected_without_calling_app():
    spy, wire = await _call([b"a" * 11], b"11")

    assert wire.status == 413
    assert wire.json_body == EXPECTED_413
    assert wire.headers["content-type"] == "application/json"
    assert spy.called is False


async def test_declared_content_length_is_rejected_before_any_body_is_read():
    wire = _Wire([b"a" * 11])
    spy = _SpyApp()
    await BodySizeLimitMiddleware(spy, max_bytes=LIMIT)(_scope(b"11"), wire.receive, wire.send)

    # The fast path must not consume the body stream at all.
    assert await wire.receive() == {"type": "http.request", "body": b"a" * 11, "more_body": False}


async def test_chunked_body_over_limit_without_content_length_is_rejected():
    spy, wire = await _call([b"a" * 11])  # no Content-Length header at all

    assert wire.status == 413
    assert wire.json_body == EXPECTED_413
    assert spy.completed is False
    assert spy.body_bytes_received == 0  # the oversized chunk is withheld from the app


async def test_body_split_across_chunks_is_rejected_once_cumulative_size_exceeds_limit():
    spy, wire = await _call([b"a" * 4] * 5)  # 20 bytes total, no Content-Length

    assert wire.status == 413
    assert wire.json_body == EXPECTED_413
    assert spy.completed is False
    # Chunks 1-2 (8 bytes) were within the limit; chunk 3 crossed it and was
    # withheld, so the app never saw more than LIMIT bytes.
    assert spy.body_bytes_received == 8
    assert spy.received_messages[-1] == {"type": "http.disconnect"}
    # Exactly one response reached the client: the 413, no downstream leakage.
    assert [m["type"] for m in wire.sent] == ["http.response.start", "http.response.body"]


async def test_content_length_that_understates_the_real_body_is_still_caught():
    spy, wire = await _call([b"a" * 6, b"a" * 6], b"5")

    assert wire.status == 413
    assert spy.completed is False


async def test_body_exactly_at_limit_is_accepted_and_passed_through_unchanged():
    chunks = [b"a" * 5, b"a" * 5]
    spy, wire = await _call(chunks, b"10")

    assert wire.status == 200
    assert spy.completed is True
    assert spy.body_bytes_received == LIMIT
    # Within the limit the middleware is transparent: same messages, same chunk boundaries.
    assert spy.received_messages == _body_messages(chunks)


async def test_body_below_limit_is_accepted():
    spy, wire = await _call([b"abc"], b"3")

    assert wire.status == 200
    assert spy.body_bytes_received == 3


async def test_empty_body_and_zero_content_length_are_accepted():
    spy, wire = await _call([], b"0")

    assert wire.status == 200
    assert spy.completed is True


@pytest.mark.parametrize(
    "bad_value",
    [b"abc", b"-1", b"+5", b"1_0", b"1.5", b"0x10", b"", b"   ", "١٢٣".encode()],
)
async def test_malformed_content_length_is_rejected_with_400(bad_value):
    spy, wire = await _call([b"abc"], bad_value)

    assert wire.status == 400
    assert wire.json_body == {
        "error": "invalid_content_length",
        "message": "Invalid Content-Length header",
    }
    assert spy.called is False


async def test_duplicate_content_length_headers_are_rejected_with_400():
    spy, wire = await _call([b"abc"], b"3", b"3")

    assert wire.status == 400
    assert spy.called is False


async def test_rejection_closes_the_connection():
    _, wire = await _call([b"a" * 11], b"11")

    assert wire.headers["connection"] == "close"


async def test_non_http_scopes_are_passed_through_untouched():
    seen = {}

    async def downstream(scope, receive, send):
        seen["scope"], seen["receive"], seen["send"] = scope, receive, send

    wire = _Wire([])
    scope = _scope(scope_type="lifespan")
    await BodySizeLimitMiddleware(downstream, max_bytes=LIMIT)(scope, wire.receive, wire.send)

    assert seen == {"scope": scope, "receive": wire.receive, "send": wire.send}


async def test_unrelated_downstream_errors_still_propagate_when_within_limit():
    async def broken(scope, receive, send):
        raise ValueError("a real bug, not a size rejection")

    middleware = BodySizeLimitMiddleware(broken, max_bytes=LIMIT)
    wire = _Wire([b"abc"])

    with pytest.raises(ValueError, match="a real bug"):
        await middleware(_scope(b"3"), wire.receive, wire.send)


async def test_downstream_response_already_started_is_not_overwritten_or_truncated():
    """If the app has already begun its own response when the limit is
    crossed, the middleware must not inject a second response start."""

    async def early_responder(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        while (await receive())["type"] == "http.request":
            pass
        await send({"type": "http.response.body", "body": b"partial-ok"})

    middleware = BodySizeLimitMiddleware(early_responder, max_bytes=LIMIT)
    wire = _Wire([b"a" * 6, b"a" * 6])
    await middleware(_scope(), wire.receive, wire.send)

    starts = [m for m in wire.sent if m["type"] == "http.response.start"]
    assert len(starts) == 1 and starts[0]["status"] == 200
    assert wire.sent[-1] == {"type": "http.response.body", "body": b"partial-ok"}

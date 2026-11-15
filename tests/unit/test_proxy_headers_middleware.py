"""ProxyHeadersMiddleware: forwarded headers are honoured only from trusted
proxy addresses, and they are applied to the ASGI scope the downstream app
actually reads (Request.client has no setter)."""
import pytest
from starlette.requests import Request

from app.api.middleware.proxy_headers import ProxyHeadersMiddleware

pytestmark = pytest.mark.asyncio


def _scope(client_ip: str, headers: dict[str, str]) -> dict:
    raw_headers = [(b"host", b"internal-proxy:8000")] + [
        (name.lower().encode("latin-1"), value.encode("latin-1"))
        for name, value in headers.items()
    ]
    return {
        "type": "http",
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "scheme": "http",
        "server": ("127.0.0.1", 8000),
        "client": (client_ip, 51000),
        "headers": raw_headers,
    }


async def _run(middleware: ProxyHeadersMiddleware, scope: dict) -> Request:
    seen: dict = {}

    async def app(inner_scope, receive, send):
        seen["request"] = Request(inner_scope)

    middleware._app = app

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        pass

    await middleware(scope, receive, send)
    return seen["request"]


async def test_trusted_proxy_forwarded_headers_are_applied_to_scope():
    middleware = ProxyHeadersMiddleware(app=None, trusted_ips=["10.0.0.0/8"])
    request = await _run(
        middleware,
        _scope(
            "10.1.2.3",
            {
                "x-forwarded-for": "203.0.113.9, 10.1.2.3",
                "x-forwarded-proto": "https",
                "x-forwarded-host": "api.example.com",
            },
        ),
    )

    assert request.client.host == "203.0.113.9"
    assert request.url.scheme == "https"
    assert request.headers["host"] == "api.example.com"
    # Exactly one Host header remains after the rewrite.
    assert [n for n, _ in request.scope["headers"] if n == b"host"] == [b"host"]


async def test_untrusted_peer_forwarded_headers_are_ignored():
    middleware = ProxyHeadersMiddleware(app=None, trusted_ips=["10.0.0.0/8"])
    request = await _run(
        middleware,
        _scope(
            "198.51.100.7",
            {
                "x-forwarded-for": "203.0.113.9",
                "x-forwarded-proto": "https",
                "x-forwarded-host": "evil.example",
            },
        ),
    )

    assert request.client.host == "198.51.100.7"
    assert request.url.scheme == "http"
    assert request.headers["host"] == "internal-proxy:8000"


async def test_malformed_forwarded_values_are_rejected_not_guessed():
    middleware = ProxyHeadersMiddleware(app=None, trusted_ips=["10.0.0.0/8"])
    request = await _run(
        middleware,
        _scope(
            "10.9.9.9",
            {
                "x-forwarded-for": "not-an-ip",
                "x-forwarded-proto": "gopher",
                "x-forwarded-host": "bad host\r\nX-Injected: 1",
            },
        ),
    )

    assert request.client.host == "10.9.9.9"
    assert request.url.scheme == "http"
    assert request.headers["host"] == "internal-proxy:8000"


async def test_non_http_scopes_pass_through_untouched():
    middleware = ProxyHeadersMiddleware(app=None, trusted_ips=["10.0.0.0/8"])
    called = {}

    async def app(scope, receive, send):
        called["scope"] = scope

    middleware._app = app
    lifespan_scope = {"type": "lifespan"}
    await middleware(lifespan_scope, None, None)
    assert called["scope"] is lifespan_scope

"""Proxy headers middleware for trusted reverse proxy support.

Only trusts X-Forwarded-* headers when the immediate peer is inside one of
the configured trusted proxy CIDR ranges. Requests from any other address
keep their real peer address and scheme; their forwarded headers are
ignored entirely, so a client can never spoof its address (and thereby
escape the per-IP rate limit) or its scheme.

Implemented as a pure ASGI middleware that rewrites the request *scope*:

* ``scope["client"]`` is what ``Request.client`` reads (it is a read-only
  property with no setter, so assigning to it is not possible), and it is
  the value the rate limiter keys its per-IP bucket on.
* ``scope["scheme"]`` is what ``Request.url.scheme`` reads.
* the ``host`` header entry in ``scope["headers"]`` is what
  ``TrustedHostMiddleware`` and ``Request.url.netloc`` read.

Rewriting the scope (rather than attributes on a Request object created by
``BaseHTTPMiddleware``) is the only form every downstream consumer actually
sees, and it keeps this layer off the ``BaseHTTPMiddleware`` response
wrapper, which matters for the long-lived SSE responses this API serves.
"""
import ipaddress

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

_ALLOWED_SCHEMES = {"http", "https"}
_WEBSOCKET_SCHEME = {"http": "ws", "https": "wss"}


class ProxyHeadersMiddleware:
    """Apply X-Forwarded-For / -Proto / -Host only from trusted proxy IPs."""

    def __init__(self, app: ASGIApp, trusted_ips: list[str]):
        self._app = app
        self._trusted_networks = [
            ipaddress.ip_network(ip, strict=False) for ip in trusted_ips
        ]

    def _is_trusted(self, client_ip: str) -> bool:
        try:
            client = ipaddress.ip_address(client_ip)
        except ValueError:
            return False
        return any(client in net for net in self._trusted_networks)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            if client and self._is_trusted(client[0]):
                self._apply_forwarded_headers(scope, client)
        await self._app(scope, receive, send)

    def _apply_forwarded_headers(self, scope: Scope, client: tuple) -> None:
        headers = Headers(scope=scope)

        # X-Forwarded-For: the first (leftmost) address is the original
        # client. Anything that does not parse as an IP address is ignored
        # rather than guessed at.
        forwarded_for = headers.get("x-forwarded-for")
        if forwarded_for:
            original_ip = forwarded_for.split(",")[0].strip()
            try:
                ipaddress.ip_address(original_ip)
            except ValueError:
                pass
            else:
                scope["client"] = (original_ip, client[1])

        # X-Forwarded-Proto: only http/https (mapped to ws/wss for
        # websocket scopes); any other value is ignored.
        forwarded_proto = headers.get("x-forwarded-proto")
        if forwarded_proto:
            scheme = forwarded_proto.split(",")[0].strip().lower()
            if scheme in _ALLOWED_SCHEMES:
                scope["scheme"] = (
                    _WEBSOCKET_SCHEME[scheme] if scope["type"] == "websocket" else scheme
                )

        # X-Forwarded-Host: replaces the Host header the downstream app sees,
        # so TrustedHostMiddleware validates the public host, not the
        # proxy's internal one. Must be a single, header-safe token.
        forwarded_host = headers.get("x-forwarded-host")
        if forwarded_host:
            host = forwarded_host.split(",")[0].strip()
            if host and _is_header_safe(host):
                scope["headers"] = [
                    (name, value) for name, value in scope["headers"] if name != b"host"
                ] + [(b"host", host.encode("latin-1"))]


def _is_header_safe(value: str) -> bool:
    """True only for a value that can be a single header line: latin-1
    encodable with no whitespace or control characters."""
    try:
        value.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return not any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)

"""Outbound HTTP for integration connectors, built on the platform's
hardened fetch primitives (https only, default port, every resolved
address must be public, connect to the vetted IP, no redirects)."""
from dataclasses import dataclass

import httpx

from app.core.config import get_settings
from app.tools.base import ToolExecutionError
from app.tools.http_fetch_tool import resolve_public_address, validate_url

_MAX_BYTES = 64 * 1024


class ConnectorHttpError(Exception):
    """``sent`` is False only when the request certainly never reached the
    service (refused URL/address, connection not established); otherwise the
    service may have received and acted on it."""

    def __init__(self, message: str, *, sent: bool = False):
        super().__init__(message)
        self.sent = sent


@dataclass(frozen=True)
class HttpResult:
    status: int
    body: str


async def request(
    method: str, url: str, *, headers: dict[str, str] | None = None,
    form: dict[str, str] | None = None, json_body: object | None = None,
) -> HttpResult:
    settings = get_settings()
    try:
        host, path = validate_url(url)
        address = await resolve_public_address(host)
    except ToolExecutionError as exc:
        raise ConnectorHttpError(str(exc)) from exc
    target = f"[{address}]" if ":" in address else address
    content = None
    send_headers = dict(headers or {})
    if json_body is not None:
        import json as _json

        content = _json.dumps(json_body).encode("utf-8")
        send_headers.setdefault("Content-Type", "application/json")
    try:
        async with httpx.AsyncClient(
            timeout=settings.http_fetch_timeout_seconds, follow_redirects=False, trust_env=False
        ) as client:
            async with client.stream(
                method, f"https://{target}{path}",
                headers={"Host": host, "User-Agent": "ai-agent-platform-connector/1.0", **send_headers},
                data=form, content=content, extensions={"sni_hostname": host},
            ) as response:
                received = bytearray()
                async for chunk in response.aiter_bytes():
                    received.extend(chunk)
                    if len(received) >= _MAX_BYTES:
                        del received[_MAX_BYTES:]
                        break
                return HttpResult(response.status_code, bytes(received).decode("utf-8", errors="replace"))
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise ConnectorHttpError("The service could not be reached") from exc
    except httpx.HTTPError as exc:
        raise ConnectorHttpError("The service did not answer the request", sent=True) from exc

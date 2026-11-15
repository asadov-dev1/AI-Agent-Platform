"""Project-scoped host port allocation for AI-Agent-Platform.

The platform must coexist with other projects on the same machine, so host
published ports are configurable and project specific. Internal container
ports remain on stable service names: container-to-container communication
(and the in-container health check) always target the container's own port,
while only the host-facing mapping changes when a host port is occupied.

Port selection policy (deterministic; never takes over another project):

  1. Respect ``API_HOST_PORT`` when it is a valid, available port.
  2. Otherwise fall back to the documented default (``8001``).
  3. If even the default is occupied, fail clearly -- never silently bind to
     a different port while leaving frontend URLs, CORS, trusted hosts or
     health checks pointing at the old one, and never stop or reconfigure
     the occupying process.

The occupancy check is read-only (a connect probe against 127.0.0.1) and is
injectable, so tests can simulate conflicts without touching real processes.

Documented host port allocation range: ``8001-8010``. If the default and the
configured port are both occupied, pick any free port in this range and set
``API_HOST_PORT`` explicitly (then also update CORS_ALLOWED_ORIGINS /
TRUSTED_HOSTS / NEXT_PUBLIC_API_URL to match).
"""

from __future__ import annotations

import os
import socket
from collections.abc import Callable
from dataclasses import dataclass


class PortConfigurationError(RuntimeError):
    """Raised when the configured host port is invalid or occupied."""


#: Container port uvicorn binds inside the api container. Stable; never the
#: thing that conflicts with another project on the host.
CONTAINER_API_PORT = 8000
#: Documented default host port when API_HOST_PORT is unset and free.
DEFAULT_API_HOST_PORT = 8001
#: Suggested inclusive range an operator may pick from when the default is
#: occupied by a neighbouring project.
ALLOCATION_RANGE_FIRST = 8001
ALLOCATION_RANGE_LAST = 8010

_MIN_PORT = 1
_MAX_PORT = 65535


def _parse_port(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise PortConfigurationError(
            f"API_HOST_PORT must be an integer port (1-65535), got {raw!r}"
        ) from exc


def _default_port_occupied(port: int) -> bool:
    """Read-only probe: does something already listen on 127.0.0.1:port?

    Never stops, kills, or reconfigures another process. A refused
    connection means the port appears free; any successful connect means it
    is occupied (by this or another project).
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.25)
        try:
            s.connect(("127.0.0.1", port))
            return True
        except OSError:
            return False


@dataclass(frozen=True)
class PortAllocation:
    host_port: int
    container_port: int = CONTAINER_API_PORT
    source: str = "default"  # "env" or "default"


def allocate_api_host_port(
    raw: str | None = None,
    occupied_check: Callable[[int], bool] | None = None,
) -> PortAllocation:
    """Select the host port the API is published on.

    ``raw`` defaults to the ``API_HOST_PORT`` environment variable.
    ``occupied_check`` is an injectable read-only probe used by tests; in
    production it probes 127.0.0.1 without touching the occupying process.
    """
    if raw is None:
        raw = os.environ.get("API_HOST_PORT")

    parsed = _parse_port(raw)
    if parsed is None:
        return PortAllocation(
            DEFAULT_API_HOST_PORT, CONTAINER_API_PORT, "default"
        )

    if parsed < _MIN_PORT or parsed > _MAX_PORT:
        raise PortConfigurationError(
            f"API_HOST_PORT={parsed} is not a valid TCP port (1-65535)"
        )

    check = occupied_check or _default_port_occupied
    if check(parsed):
        raise PortConfigurationError(
            f"API_HOST_PORT={parsed} is already occupied by another "
            f"process. Leave that project untouched and set API_HOST_PORT "
            f"to an available port (documented range "
            f"{ALLOCATION_RANGE_FIRST}-{ALLOCATION_RANGE_LAST}, default "
            f"{DEFAULT_API_HOST_PORT}), then update CORS_ALLOWED_ORIGINS, "
            f"TRUSTED_HOSTS and NEXT_PUBLIC_API_URL to match."
        )

    return PortAllocation(parsed, CONTAINER_API_PORT, "env")


def effective_public_base_url(host_port: int) -> str:
    """The public base URL clients should use to reach the API on the host.

    Intended for startup logging and operator-facing summaries only -- it
    carries no secrets.
    """
    return f"http://127.0.0.1:{host_port}"

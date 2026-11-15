"""Safe, mock-based tests for project-scoped host port allocation.

These tests never touch real processes, never bind real sockets, and never
stop or reconfigure anything. Port occupancy is simulated by an injectable
probe, so conflict handling is verified without disturbing other projects.
"""

import pytest

from app.core.ports import (
    ALLOCATION_RANGE_FIRST,
    ALLOCATION_RANGE_LAST,
    CONTAINER_API_PORT,
    DEFAULT_API_HOST_PORT,
    PortAllocation,
    PortConfigurationError,
    allocate_api_host_port,
    effective_public_base_url,
)


def _occupied(port: int):
    """Read-only simulated probe: return True if `port` is occupied."""
    return port in OCCUPIED


OCCUPIED = set()


def test_default_port_used_when_free(monkeypatch):
    monkeypatch.setenv("API_HOST_PORT", "")
    OCCUPIED.clear()
    alloc = allocate_api_host_port(occupied_check=_occupied)
    assert alloc == PortAllocation(
        host_port=DEFAULT_API_HOST_PORT,
        container_port=CONTAINER_API_PORT,
        source="default",
    )
    assert effective_public_base_url(alloc.host_port) == (
        f"http://127.0.0.1:{DEFAULT_API_HOST_PORT}"
    )


def test_explicit_available_port_respected(monkeypatch):
    OCCUPIED.clear()
    alloc = allocate_api_host_port("9001", occupied_check=_occupied)
    assert alloc.host_port == 9001
    assert alloc.source == "env"
    assert alloc.container_port == CONTAINER_API_PORT


def test_explicit_occupied_port_raises_without_taking_it(monkeypatch):
    OCCUPIED.clear()
    OCCUPIED.add(8000)  # simulate a neighbour on port 8000
    with pytest.raises(PortConfigurationError, match="already occupied"):
        allocate_api_host_port("8000", occupied_check=_occupied)
    # The occupying port remains "occupied" -- we never touched it.
    assert 8000 in OCCUPIED


def test_invalid_port_raises(monkeypatch):
    OCCUPIED.clear()
    with pytest.raises(PortConfigurationError, match="integer port"):
        allocate_api_host_port("not-a-port", occupied_check=_occupied)


def test_out_of_range_port_raises(monkeypatch):
    OCCUPIED.clear()
    with pytest.raises(PortConfigurationError, match="valid TCP port"):
        allocate_api_host_port("70000", occupied_check=_occupied)


def test_allocation_range_bounds_are_documented():
    assert ALLOCATION_RANGE_FIRST == 8001
    assert ALLOCATION_RANGE_LAST == 8010


def test_allocation_range_is_within_valid_tcp_range():
    assert 1 <= ALLOCATION_RANGE_FIRST <= ALLOCATION_RANGE_LAST <= 65535


def test_default_is_within_allocation_range():
    assert ALLOCATION_RANGE_FIRST <= DEFAULT_API_HOST_PORT <= ALLOCATION_RANGE_LAST


def test_base_url_uses_selected_port_not_hardcoded_8000():
    alloc = PortAllocation(host_port=8001, container_port=8000, source="default")
    assert "8000" not in effective_public_base_url(alloc.host_port)
    assert effective_public_base_url(alloc.host_port) == "http://127.0.0.1:8001"

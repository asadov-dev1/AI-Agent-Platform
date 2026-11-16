"""Process lifecycle: draining flag for graceful shutdown.

When the process receives SIGTERM, uvicorn stops accepting connections and
waits for in-flight requests (``--timeout-graceful-shutdown``), then runs the
lifespan shutdown. ``begin_draining`` flips the flag at the very start of that
shutdown so /ready reports 503 to any health probe still running, and long
lived streams can stop promptly.
"""
import threading

_draining = threading.Event()


def begin_draining() -> None:
    _draining.set()


def is_draining() -> bool:
    return _draining.is_set()


def reset_for_tests() -> None:
    _draining.clear()

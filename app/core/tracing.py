"""Distributed tracing without a vendor SDK: W3C Trace Context propagation.

* An inbound ``traceparent`` header (validated strictly) continues the
  caller's trace; otherwise a new trace is started.
* ``trace_id`` / ``span_id`` live in contextvars and are stamped on every
  log record (app/core/logging.py), so one trace id joins the API request,
  the Celery task it caused and every log line in between.
* ``inject_headers()`` is how outbound hops (Celery publish, provider HTTP
  calls) carry the context; ``app/workers/celery_app.py`` wires Celery.
* ``span()`` records a timed, named unit of work as a structured log event
  (``trace_span``) and as a Prometheus histogram, which is enough to
  reconstruct a trace from the log pipeline. An OTLP exporter can later
  consume the same ids -- the wire format is already standard.

Span attributes are passed through redaction; never put user content in them.
"""
import contextvars
import re
import secrets
import time
from contextlib import contextmanager
from typing import Iterator

from app.core.logging import get_logger
from app.core.redaction import redact_value

trace_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="-")
span_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("span_id", default="-")

_TRACEPARENT = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{8,64}$")
_logger = get_logger("trace")


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def parse_traceparent(header: str | None) -> tuple[str, str] | None:
    """(trace_id, parent_span_id) or None for anything malformed/all-zero."""
    if not header:
        return None
    match = _TRACEPARENT.match(header.strip().lower())
    if not match:
        return None
    trace_id, span_id, _flags = match.groups()
    if trace_id == "0" * 32 or span_id == "0" * 16:
        return None
    return trace_id, span_id


def safe_request_id(value: str | None) -> str | None:
    """Client-supplied request ids end up in logs and headers: accept only a
    conservative charset/length so they cannot forge log lines."""
    if value and _REQUEST_ID.match(value):
        return value
    return None


def current_traceparent() -> str | None:
    trace_id, span_id = trace_id_var.get(), span_id_var.get()
    if trace_id == "-" or span_id == "-":
        return None
    return f"00-{trace_id}-{span_id}-01"


def inject_headers(headers: dict | None = None) -> dict:
    headers = {} if headers is None else headers
    value = current_traceparent()
    if value:
        headers["traceparent"] = value
    return headers


@contextmanager
def trace_context(traceparent: str | None = None) -> Iterator[None]:
    """Adopts an inbound traceparent (or starts a trace) for the block."""
    parsed = parse_traceparent(traceparent)
    trace_id = parsed[0] if parsed else new_trace_id()
    t_token = trace_id_var.set(trace_id)
    s_token = span_id_var.set(new_span_id())
    try:
        yield
    finally:
        span_id_var.reset(s_token)
        trace_id_var.reset(t_token)


@contextmanager
def span(name: str, **attributes) -> Iterator[dict]:
    """Timed child span. Yields a mutable attribute dict."""
    from app.core.metrics import SPAN_DURATION  # local: metrics imports logging

    parent = span_id_var.get()
    token = span_id_var.set(new_span_id())
    attrs: dict = dict(attributes)
    started = time.perf_counter()
    status = "ok"
    try:
        yield attrs
    except BaseException as exc:
        status = "error"
        attrs["error_type"] = type(exc).__name__
        raise
    finally:
        duration = time.perf_counter() - started
        SPAN_DURATION.labels(name, status).observe(duration)
        _logger.info(
            "trace_span",
            extra={
                "span_name": name,
                "parent_span_id": parent,
                "duration_ms": round(duration * 1000, 2),
                "status": status,
                "attributes": redact_value(attrs),
            },
        )
        span_id_var.reset(token)

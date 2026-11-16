import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from app.core.logging import request_id_var
from app.core.tracing import safe_request_id, span_id_var, trace_context, trace_id_var


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Request correlation: a request id (client-supplied only if it is a
    safe token, so it cannot forge log lines) plus W3C trace context.
    An inbound ``traceparent`` continues the caller's trace; the response
    carries ``X-Request-ID`` and ``X-Trace-ID`` for support correlation."""

    async def dispatch(self, request: Request, call_next):
        request_id = safe_request_id(request.headers.get("X-Request-ID")) or str(uuid.uuid4())
        token = request_id_var.set(request_id)
        try:
            with trace_context(request.headers.get("traceparent")):
                trace_id = trace_id_var.get()
                request.state.trace_id = trace_id
                request.state.span_id = span_id_var.get()
                response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Trace-ID"] = trace_id
        return response

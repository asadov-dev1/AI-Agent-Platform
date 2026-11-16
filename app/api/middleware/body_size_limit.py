import re

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import get_logger

logger = get_logger(__name__)


class _InvalidContentLength(ValueError):
    """The Content-Length header is present but not a valid length."""


def _declared_content_length(scope: Scope) -> int | None:
    """Returns the declared Content-Length, None if absent.

    Raises _InvalidContentLength if the header is malformed. Validation
    is strict on purpose: only ASCII digits are accepted (int() alone
    would also accept "+5", " 5", "1_0"), and more than one
    Content-Length header is ambiguous request framing, so it is
    rejected rather than guessed at.
    """
    values = [value for name, value in scope["headers"] if name == b"content-length"]
    if not values:
        return None
    if len(values) > 1:
        raise _InvalidContentLength("multiple Content-Length headers")
    raw = values[0].strip()
    if not raw.isdigit():  # bytes.isdigit() is ASCII-only; empty -> False
        raise _InvalidContentLength("non-numeric Content-Length")
    try:
        return int(raw)
    except ValueError as exc:  # e.g. digit string beyond int-conversion limits
        raise _InvalidContentLength("unparseable Content-Length") from exc


def _rejection(status_code: int, error: str, message: str) -> JSONResponse:
    # "Connection: close": the unread remainder of the body is still on
    # the wire. Closing the connection guarantees those bytes can never
    # be parsed as the start of a following keep-alive request.
    return JSONResponse(
        status_code=status_code,
        content={"error": error, "message": message},
        headers={"Connection": "close"},
    )


class BodySizeLimitMiddleware:
    """Enforces settings.max_request_body_bytes on every HTTP request,
    whether or not the client declares a Content-Length.

    Pure ASGI (not BaseHTTPMiddleware) because the limit must be
    enforced on the raw ASGI body stream:

    1. A valid Content-Length above the limit is rejected immediately
       (413), before the application is invoked at all.
    2. A malformed Content-Length is rejected (400), never ignored.
    3. Otherwise the body stream is metered as it is pulled through
       receive(): the moment cumulative bytes exceed the limit the
       request is answered with 413 and the application is handed
       http.disconnect instead of further data, so an oversized
       chunked / Content-Length-less body is never fully buffered by
       FastAPI/Pydantic. Bytes are only counted, never stored, so this
       adds no buffering of its own; requests within the limit see the
       exact same messages they would without this middleware.

    The 413/400 responses are produced here rather than via AppError
    because ExceptionMiddleware sits inside this layer. They still pass
    outward through the request-ID and security-header middleware.
    """

    def __init__(
        self,
        app: ASGIApp,
        max_bytes: int,
        route_limits: tuple[tuple[str, re.Pattern[str], int], ...] = (),
    ) -> None:
        """route_limits: (METHOD, path pattern, max bytes) overrides for
        the few routes that legitimately accept a larger body (file
        upload). Matched with fullmatch, so an override can never widen
        the limit for a neighbouring path."""
        self._app = app
        self._max_bytes = max_bytes
        self._route_limits = route_limits

    def _limit_for(self, scope: Scope) -> int:
        for method, pattern, limit in self._route_limits:
            if scope["method"] == method and pattern.fullmatch(scope["path"]):
                return limit
        return self._max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        max_bytes = self._limit_for(scope)

        try:
            declared = _declared_content_length(scope)
        except _InvalidContentLength:
            logger.warning("request_invalid_content_length", extra={"path": scope["path"]})
            await _rejection(400, "invalid_content_length", "Invalid Content-Length header")(
                scope, receive, send
            )
            return

        if declared is not None and declared > max_bytes:
            self._log_too_large(scope, max_bytes)
            await _rejection(413, "payload_too_large", "Request body too large")(
                scope, receive, send
            )
            return

        received = 0
        rejected = False  # limit crossed: stop delivering body data
        responded = False  # this middleware sent the 413: drop downstream output
        response_started = False  # downstream began its own response

        async def metered_receive() -> Message:
            nonlocal received, rejected, responded
            if rejected:
                return {"type": "http.disconnect"}

            message = await receive()
            if message["type"] != "http.request":
                return message

            received += len(message.get("body", b""))
            if received <= max_bytes:
                return message

            rejected = True
            self._log_too_large(scope, max_bytes)
            if not response_started:
                # Uses the original send: downstream output is dropped
                # from here on (see guarded_send).
                responded = True
                await _rejection(413, "payload_too_large", "Request body too large")(
                    scope, receive, send
                )
            # The oversized chunk is withheld; downstream sees the
            # client as gone and stops reading.
            return {"type": "http.disconnect"}

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            if responded:
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self._app(scope, metered_receive, guarded_send)
        except Exception:
            # After a rejection the response is already on the wire; the
            # downstream error is just fallout from the disconnect it
            # was handed. Anything else is a real failure: propagate.
            if not rejected:
                raise

    def _log_too_large(self, scope: Scope, limit: int) -> None:
        logger.warning(
            "request_body_too_large",
            extra={"path": scope["path"], "limit_bytes": limit},
        )

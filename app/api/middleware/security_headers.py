from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Adds baseline security response headers (Master Spec Sec. 14).

    These are cheap, standard, non-controversial defenses -- no reason
    they were previously missing beyond an oversight. Not exhaustive
    (no CSP, since this is a pure JSON API with no HTML rendering to
    protect -- a CSP header with no real policy behind it would be
    decorative, not protective).
    """

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        return response

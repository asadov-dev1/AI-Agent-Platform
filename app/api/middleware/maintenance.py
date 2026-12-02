"""Maintenance mode (super-admin setting ``maintenance``).

While enabled, API calls answer 503 ``maintenance_mode`` except the paths
an operator needs to sign in, inspect health and switch the mode off
again, and inbound payment webhooks (Stripe retries are not something to
drop on the floor). The setting is read through the platform-settings
cache, so toggling it never touches running services.

Fails open: if the setting cannot be read the request proceeds. This is
an availability control, not a security boundary.
"""
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.logging import get_logger

logger = get_logger(__name__)

_EXEMPT_PREFIXES = (
    "/health",
    "/ready",
    "/live",
    "/metrics",
    "/api/v1/auth/",
    "/api/v1/super-admin",
    "/api/v1/public/config",
    "/api/v1/public/contact",
    "/api/v1/billing/webhooks",
)


class MaintenanceModeMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") == "OPTIONS":
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")
        if not path.startswith("/api/") or path.startswith(_EXEMPT_PREFIXES):
            await self.app(scope, receive, send)
            return
        try:
            from app.services.platform_settings_service import get_settings_document

            maintenance = (await get_settings_document()).maintenance
        except Exception:  # noqa: BLE001 - fail open, see module docstring
            logger.warning("maintenance_check_unavailable")
            await self.app(scope, receive, send)
            return
        if not maintenance.enabled:
            await self.app(scope, receive, send)
            return
        response = JSONResponse(
            status_code=503,
            content={
                "error": "maintenance_mode",
                "detail": maintenance.message or "The platform is undergoing maintenance. Please try again shortly.",
            },
            headers={"Retry-After": "120"},
        )
        await response(scope, receive, send)

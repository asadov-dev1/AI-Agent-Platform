import re
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware

from app.api.dependencies.features import feature_gate
from app.api.middleware.body_size_limit import BodySizeLimitMiddleware
from app.api.middleware.maintenance import MaintenanceModeMiddleware
from app.api.middleware.error_handling import register_exception_handlers
from app.api.middleware.request_id import RequestIDMiddleware
from app.api.middleware.security_headers import SecurityHeadersMiddleware
from app.api.routes import (
    public,
    super_admin,
    support_access,
    admin,
    admin_billing,
    agent_runtime,
    billing,
    agents,
    approvals,
    auth,
    auth_security,
    browser,
    developer,
    developer_webhooks,
    devices,
    integrations,
    marketplace,
    marketplace_admin,
    marketplace_publisher,
    media,
    proactive,
    catalog,
    chat,
    conversations,
    autonomy,
    extension,
    evaluations,
    executions,
    files,
    health,
    knowledge,
    memory,
    metrics,
    notifications,
    ops,
    organizations,
    prometheus,
    providers,
    realtime,
    research,
    code,
    sandbox,
    sso,
    tool_operations,
    usage,
    workflows,
    workspaces,
)
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.ports import PortConfigurationError, allocate_api_host_port
from app.database.session import dispose_engine, init_engine

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    settings = get_settings()
    init_engine(settings)
    try:
        allocation = allocate_api_host_port()
    except PortConfigurationError as exc:
        logger.error("port_configuration_failed", error=str(exc))
        raise
    logger.info(
        "application_startup",
        extra={
            "environment": settings.environment,
            "api_host_port": allocation.host_port,
            "api_container_port": allocation.container_port,
            "port_source": allocation.source,
        },
    )
    yield
    # Shutdown: stop reporting ready, then release the pool. uvicorn has
    # already stopped accepting and drained in-flight requests
    # (--timeout-graceful-shutdown).
    from app.core.lifecycle import begin_draining

    begin_draining()
    await dispose_engine()
    logger.info("application_shutdown")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="AI Agent Platform",
        version="1.0.0",
        lifespan=lifespan,
        # Never expose interactive API docs in production -- they leak
        # schema/internal detail to anyone who finds the URL.
        docs_url="/docs" if not settings.is_production else None,
        redoc_url="/redoc" if not settings.is_production else None,
    )

    # Trusted hosts middleware (must be first to validate Host header early)
    if settings.is_production:
        allowed_hosts = [h.strip() for h in settings.trusted_hosts.split(",") if h.strip()]
        if allowed_hosts:
            app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    # Proxy headers middleware (for reverse proxy support)
    # Only trust X-Forwarded-* headers from configured trusted proxy IPs
    if settings.proxy_trusted_ips.strip():
        from app.api.middleware.proxy_headers import ProxyHeadersMiddleware
        trusted_ips = [ip.strip() for ip in settings.proxy_trusted_ips.split(",") if ip.strip()]
        app.add_middleware(ProxyHeadersMiddleware, trusted_ips=trusted_ips)

    origins = [o.strip() for o in settings.cors_allowed_origins.split(",") if o.strip()]
    if settings.is_production and "*" in origins:
        raise RuntimeError("Wildcard CORS origin is not permitted in production")
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            # Every method the API actually serves. PATCH/PUT/DELETE were
            # missing, so browsers blocked updates and deletes (workspaces,
            # projects, ...) at the preflight even though the routes exist.
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            # Last-Event-ID is the SSE resume cursor; X-Request-ID lets a
            # client supply/correlate its own request id. Idempotency-Key is
            # sent by the web client on file uploads and billing refunds;
            # without it the browser rejects those requests at the preflight.
            allow_headers=[
                "Authorization", "Content-Type", "Idempotency-Key",
                "Last-Event-ID", "X-Request-ID", "traceparent",
            ],
            expose_headers=["X-Request-ID", "X-Trace-ID", "Retry-After", "Content-Disposition"],
            max_age=600,
        )

    app.add_middleware(
        BodySizeLimitMiddleware,
        max_bytes=settings.max_request_body_bytes,
        # File upload is the one route that accepts a larger body: the
        # file limit plus room for the multipart envelope.
        route_limits=(
            (
                "POST",
                re.compile(r"/api/v1/projects/\d+/files"),
                max(settings.max_upload_bytes, settings.media_max_upload_bytes) + 64 * 1024,
            ),
            (
                "POST",
                re.compile(r"/api/v1/media/transcribe"),
                settings.media_max_voice_clip_bytes + 64 * 1024,
            ),
        ),
    )
    app.add_middleware(prometheus.RequestMetricsMiddleware)
    app.add_middleware(MaintenanceModeMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RequestIDMiddleware)
    register_exception_handlers(app)

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(auth_security.router)
    app.include_router(catalog.router)
    app.include_router(providers.router)
    app.include_router(conversations.router)
    app.include_router(chat.router)
    app.include_router(realtime.router)
    app.include_router(executions.router)
    app.include_router(metrics.router)
    app.include_router(organizations.router)
    app.include_router(organizations.invitations_router)
    app.include_router(organizations.admin_router)
    app.include_router(sso.router)
    app.include_router(workspaces.router)
    app.include_router(workspaces.project_router)
    app.include_router(sandbox.router)
    app.include_router(usage.router)
    app.include_router(billing.router)
    app.include_router(billing.org_router)
    app.include_router(billing.webhook_router)
    app.include_router(admin_billing.router)
    app.include_router(admin.router)
    app.include_router(files.project_files_router)
    app.include_router(files.router)
    app.include_router(approvals.router)
    app.include_router(tool_operations.router)
    app.include_router(memory.router)
    app.include_router(knowledge.router)
    app.include_router(notifications.router)
    app.include_router(developer.router)
    app.include_router(developer.public_router)
    app.include_router(developer_webhooks.router)
    app.include_router(devices.router)
    app.include_router(devices.sync_router)
    app.include_router(agents.router)
    app.include_router(agents.marketplace_router, dependencies=[Depends(feature_gate("marketplace"))])
    app.include_router(marketplace.router, dependencies=[Depends(feature_gate("marketplace"))])
    app.include_router(marketplace_publisher.router, dependencies=[Depends(feature_gate("marketplace"))])
    app.include_router(marketplace_admin.router)
    app.include_router(integrations.router)
    app.include_router(workflows.router, dependencies=[Depends(feature_gate("workflows"))])
    app.include_router(workflows.runs_router, dependencies=[Depends(feature_gate("workflows"))])
    app.include_router(workflows.webhook_router)
    app.include_router(research.router, dependencies=[Depends(feature_gate("research"))])
    app.include_router(code.router, dependencies=[Depends(feature_gate("code_workspace"))])
    app.include_router(browser.router, dependencies=[Depends(feature_gate("browser_automation"))])
    app.include_router(proactive.router)
    app.include_router(media.router)
    app.include_router(evaluations.router)
    app.include_router(autonomy.router)
    app.include_router(extension.router)
    app.include_router(ops.router)
    app.include_router(super_admin.router)
    app.include_router(support_access.router)
    app.include_router(agent_runtime.router)
    app.include_router(public.router)
    app.include_router(public.demo_router)
    app.include_router(prometheus.router)

    return app


app = create_app()

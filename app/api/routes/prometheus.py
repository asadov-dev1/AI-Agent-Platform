"""Prometheus scrape endpoint (GET /metrics).

Disabled (404) unless METRICS_TOKEN is set; when set, the scraper must
present it as a bearer token (constant-time comparison). The figures are
operational aggregates only -- counts and ages, never user content or
identifiers -- but they still describe platform activity, so the
endpoint is never anonymous.

Gauges are computed from PostgreSQL at scrape time, so every API replica
reports the same values and there is no per-process counter state to
aggregate. HTTP request counters/latency are per-process (label the
scrape target by instance).
"""
import hmac
import time

from fastapi import APIRouter, Depends, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings, get_settings
from app.core.exceptions import AuthenticationError, NotFoundError
from app.database.session import get_db_session
from app.domain.conversations.models import Execution, Outbox
from app.domain.jobs.models import BackgroundJob
from app.domain.users.models import User

router = APIRouter(tags=["monitoring"])

# Process-wide registry for request metrics (not the global default, so
# nothing else in the process can leak into the scrape).
_REQUEST_REGISTRY = CollectorRegistry()
HTTP_REQUESTS = Counter(
    "aiagent_http_requests_total",
    "HTTP requests handled",
    ["method", "route", "status"],
    registry=_REQUEST_REGISTRY,
)
HTTP_LATENCY = Histogram(
    "aiagent_http_request_duration_seconds",
    "HTTP request duration",
    ["method", "route"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
    registry=_REQUEST_REGISTRY,
)


class RequestMetricsMiddleware:
    """Counts requests and observes latency. Labels use the matched
    ROUTE TEMPLATE (``/api/v1/files/{file_id}``), never the raw path, so
    label cardinality is bounded by the number of routes and no id ever
    becomes a label. Unmatched paths share one ``unmatched`` label."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started = time.perf_counter()
        status = {"code": 500}

        async def wrapped_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self._app(scope, receive, wrapped_send)
        finally:
            route = scope.get("route")
            template = getattr(route, "path", None) or "unmatched"
            method = scope["method"]
            HTTP_REQUESTS.labels(method, template, str(status["code"])).inc()
            # SSE streams are long-lived by design; they would only skew
            # the latency histogram.
            if not template.endswith("/stream") and not template.endswith("/events/stream"):
                HTTP_LATENCY.labels(method, template).observe(time.perf_counter() - started)


def _authorize(request: Request, settings: Settings) -> None:
    if not settings.metrics_token:
        raise NotFoundError("Not found")
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        token.encode(), settings.metrics_token.encode()
    ):
        raise AuthenticationError("Invalid metrics token")


@router.get("/metrics", include_in_schema=False)
async def prometheus_metrics(
    request: Request,
    settings: Settings = Depends(get_settings),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    _authorize(request, settings)

    registry = CollectorRegistry()
    executions = Gauge(
        "aiagent_executions", "Chat executions by status", ["status"], registry=registry
    )
    for status, count in (
        await session.execute(select(Execution.status, func.count(Execution.id)).group_by(Execution.status))
    ).all():
        executions.labels(status).set(count)

    outbox = Gauge("aiagent_outbox_rows", "Outbox rows by status", ["status"], registry=registry)
    for status, count in (
        await session.execute(select(Outbox.status, func.count(Outbox.outbox_id)).group_by(Outbox.status))
    ).all():
        outbox.labels(status).set(count)

    oldest_pending = (
        await session.execute(
            select(func.extract("epoch", func.now() - func.min(Outbox.created_at))).where(
                Outbox.status == "pending"
            )
        )
    ).scalar_one()
    Gauge(
        "aiagent_outbox_oldest_pending_age_seconds",
        "Age of the oldest undispatched outbox row (0 when none)",
        registry=registry,
    ).set(float(oldest_pending or 0))

    jobs = Gauge("aiagent_background_jobs", "Background jobs by status", ["status"], registry=registry)
    for status, count in (
        await session.execute(
            select(BackgroundJob.status, func.count(BackgroundJob.id)).group_by(BackgroundJob.status)
        )
    ).all():
        jobs.labels(status).set(count)

    Gauge("aiagent_users", "Registered users", registry=registry).set(
        (await session.execute(select(func.count(User.id)))).scalar_one()
    )

    # Phase 15 service-level metrics: scrape-time operational gauges plus the
    # process-local flow metrics (provider calls, spans, slow queries, circuits).
    from app.cache.redis_client import get_redis
    from app.core.metrics import OPS_REGISTRY
    from app.services import ops_collector
    from app.services.ops_metrics_service import register_ops_gauges

    broker = Redis.from_url(settings.celery_broker_url)
    try:
        snap = await ops_collector.snapshot(session, get_redis(settings), broker, settings)
    finally:
        await broker.aclose()
    ops_registry = CollectorRegistry()
    await register_ops_gauges(ops_registry, snap, session, settings)

    body = (generate_latest(registry) + generate_latest(ops_registry)
            + generate_latest(OPS_REGISTRY) + generate_latest(_REQUEST_REGISTRY))
    return Response(content=body, media_type=CONTENT_TYPE_LATEST)

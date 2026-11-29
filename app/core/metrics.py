"""Process-local service-level metrics shared by the API and the workers.

Everything here is a *flow* metric observed inside the process that did the
work (provider calls, spans, task outcomes, slow queries, circuit state).
Durable *state* (queue depth, outbox age, spend, ...) is computed from
PostgreSQL/Redis at scrape time by app/services/ops_metrics_service.py, so
replicas never disagree about it.

The API serves OPS_REGISTRY from ``GET /metrics``; Celery workers serve the
same registry on WORKER_METRICS_PORT (app/workers/worker_ops.py). A dedicated
registry (not the global default) keeps unrelated libraries out of the scrape.

Label values are always bounded enums or route/task/model names -- never a
user id, token, URL query or free text.
"""
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

OPS_REGISTRY = CollectorRegistry()

_LATENCY = (0.005, 0.025, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300)

SPAN_DURATION = Histogram(
    "aiagent_span_duration_seconds", "Traced span duration", ["span", "status"],
    buckets=_LATENCY, registry=OPS_REGISTRY,
)
PROVIDER_REQUESTS = Counter(
    "aiagent_provider_requests_total", "Outbound provider calls", ["provider", "outcome"],
    registry=OPS_REGISTRY,
)
PROVIDER_LATENCY = Histogram(
    "aiagent_provider_request_duration_seconds", "Outbound provider call latency", ["provider"],
    buckets=_LATENCY, registry=OPS_REGISTRY,
)
PROVIDER_TTFT = Histogram(
    "aiagent_provider_time_to_first_token_seconds",
    "Streaming provider calls: time from request to the first text delta", ["provider"],
    buckets=_LATENCY, registry=OPS_REGISTRY,
)
CIRCUIT_STATE = Gauge(
    "aiagent_circuit_breaker_state", "0=closed 1=half_open 2=open (this process)", ["name"],
    registry=OPS_REGISTRY,
)
CIRCUIT_TRANSITIONS = Counter(
    "aiagent_circuit_breaker_transitions_total", "Circuit state changes", ["name", "to_state"],
    registry=OPS_REGISTRY,
)
CELERY_TASKS = Counter(
    "aiagent_celery_tasks_total", "Celery task outcomes in this worker", ["task", "outcome"],
    registry=OPS_REGISTRY,
)
CELERY_TASK_DURATION = Histogram(
    "aiagent_celery_task_duration_seconds", "Celery task runtime", ["task"],
    buckets=_LATENCY, registry=OPS_REGISTRY,
)
DB_QUERY_DURATION = Histogram(
    "aiagent_db_query_duration_seconds", "Database statement latency", ["operation"],
    buckets=(0.001, 0.005, 0.025, 0.1, 0.25, 0.5, 1, 2.5, 5, 10), registry=OPS_REGISTRY,
)
DB_SLOW_QUERIES = Counter(
    "aiagent_db_slow_queries_total", "Statements slower than DB_SLOW_QUERY_MS", ["operation"],
    registry=OPS_REGISTRY,
)
DB_POOL_WAIT_TIMEOUTS = Counter(
    "aiagent_db_pool_checkout_failures_total", "Pool checkouts that failed (exhaustion/timeout)",
    registry=OPS_REGISTRY,
)
# Agent tool calls (app/tools/executor.py). ``tool`` is a registered tool id
# (anything else is reported as "unknown"); ``outcome`` is a fixed set.
TOOL_CALLS = Counter(
    "aiagent_tool_calls_total", "Agent tool calls by outcome", ["tool", "outcome"],
    registry=OPS_REGISTRY,
)
TOOL_DURATION = Histogram(
    "aiagent_tool_execution_duration_seconds", "Tool execute() wall time", ["tool", "outcome"],
    buckets=_LATENCY, registry=OPS_REGISTRY,
)
TOOL_DISPATCH = Histogram(
    "aiagent_tool_dispatch_duration_seconds",
    "Executor overhead before a tool runs (lookup, validation, side-effect check; approval wait excluded)",
    ["tool"], buckets=(0.0001, 0.0005, 0.001, 0.005, 0.025, 0.1, 0.5, 1), registry=OPS_REGISTRY,
)
SECURITY_EVENTS = Counter(
    "aiagent_security_events_total", "Security-relevant events observed in this process", ["event"],
    registry=OPS_REGISTRY,
)
# Execution-event retention (app/services/execution_event_retention.py).
EVENT_RETENTION_ROWS = Counter(
    "aiagent_execution_event_retention_rows_total",
    "Execution-event rows processed by retention", ["action"],  # archived | compacted
    registry=OPS_REGISTRY,
)
EVENT_RETENTION_FAILURES = Counter(
    "aiagent_execution_event_retention_failures_total",
    "Retention batches (or backlog probes) that failed and were rolled back", ["phase"],
    registry=OPS_REGISTRY,
)
EVENT_RETENTION_DURATION = Histogram(
    "aiagent_execution_event_retention_pass_duration_seconds", "Retention pass runtime",
    buckets=_LATENCY, registry=OPS_REGISTRY,
)
EVENT_RETENTION_BACKLOG = Gauge(
    "aiagent_execution_event_retention_backlog",
    "Terminal executions due for retention at the end of the last pass", ["phase"],
    registry=OPS_REGISTRY,
)

"""Query-performance monitoring for the async engine.

Hooks SQLAlchemy's cursor events on the engine's underlying sync engine:
every statement's latency feeds a histogram labelled by operation only
(SELECT/INSERT/UPDATE/DELETE/OTHER -- bounded cardinality), and statements
slower than the threshold are logged. Only the PARAMETERISED statement text is
logged, truncated, never the bound parameters, so no user data reaches logs.
"""
import re
import time

from sqlalchemy import event

from app.core.logging import get_logger
from app.core.metrics import DB_POOL_WAIT_TIMEOUTS, DB_QUERY_DURATION, DB_SLOW_QUERIES

logger = get_logger(__name__)
_OPERATION = re.compile(r"^\s*(select|insert|update|delete)\b", re.IGNORECASE)
_STATEMENT_LOG_CHARS = 400


def operation_of(statement: str) -> str:
    match = _OPERATION.match(statement)
    return match.group(1).upper() if match else "OTHER"


def install_query_monitor(engine, slow_ms: int) -> None:
    sync_engine = engine.sync_engine
    if getattr(sync_engine, "_query_monitor_installed", False):
        return
    sync_engine._query_monitor_installed = True

    @event.listens_for(sync_engine, "before_cursor_execute")
    def _before(conn, cursor, statement, parameters, context, executemany):
        conn.info.setdefault("query_start", []).append(time.perf_counter())

    @event.listens_for(sync_engine, "after_cursor_execute")
    def _after(conn, cursor, statement, parameters, context, executemany):
        starts = conn.info.get("query_start")
        if not starts:
            return
        elapsed = time.perf_counter() - starts.pop()
        operation = operation_of(statement)
        DB_QUERY_DURATION.labels(operation).observe(elapsed)
        if elapsed * 1000 >= slow_ms:
            DB_SLOW_QUERIES.labels(operation).inc()
            logger.warning(
                "slow_query",
                extra={
                    "duration_ms": round(elapsed * 1000, 1),
                    "operation": operation,
                    "statement": " ".join(statement.split())[:_STATEMENT_LOG_CHARS],
                },
            )

    @event.listens_for(sync_engine, "handle_error")
    def _error(context):
        starts = context.connection.info.get("query_start") if context.connection is not None else None
        if starts:
            starts.pop()
        if type(context.original_exception).__name__ == "TimeoutError":
            DB_POOL_WAIT_TIMEOUTS.inc()

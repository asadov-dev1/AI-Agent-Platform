"""usage_records is trusted accounting data written only by the worker.
The API must expose read endpoints for a user's own usage and no client
write endpoint (audit finding: a POST route let any account write its own
usage history, and it referenced an unimported schema).

The OpenAPI document is used rather than ``app.routes`` because FastAPI
registers included routers lazily (``_IncludedRouter``), so the flat route
list does not expose the mounted operations."""
from app.main import app


def _usage_operations() -> dict[str, set[str]]:
    paths = app.openapi()["paths"]
    return {
        path: {method.upper() for method in operations}
        for path, operations in paths.items()
        if path.startswith("/api/v1/usage")
    }


def test_usage_api_is_read_only():
    assert _usage_operations() == {
        "/api/v1/usage": {"GET"},
        "/api/v1/usage/summary": {"GET"},
        "/api/v1/usage/quota": {"GET"},
    }

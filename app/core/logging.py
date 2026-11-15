"""Structured JSON logging, configured once at process startup.

Every log record includes a request_id when available so that a single
HTTP request (or Celery task) can be traced through the logs end to end.
"""
import contextvars
import json
import logging
import sys
from datetime import datetime, timezone

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "request_id", default="-"
)


# Every attribute a bare LogRecord carries. Anything else on a record was put
# there by the caller via `extra={...}` -- that is the structured context
# (user_id, token_family_id, error_code, ...) the code attaches to its events.
_STANDARD_RECORD_ATTRIBUTES = frozenset(
    logging.LogRecord("", 0, "", 0, "", (), None).__dict__
) | {"message", "asctime"}


class JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        # Emit the caller's `extra` fields. They were previously dropped, so
        # security events (replay detection, rate-limit hits, denied tools)
        # reached the logs without the user/family/path needed to act on them.
        # A field may never overwrite the envelope above (log forging).
        for key, value in record.__dict__.items():
            if key in _STANDARD_RECORD_ATTRIBUTES or key.startswith("_"):
                continue
            payload[f"extra_{key}" if key in payload else key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JSONFormatter())
    root.addHandler(handler)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)

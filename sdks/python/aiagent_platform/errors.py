"""Exceptions raised by the SDK. Every API failure is an ``APIError``."""
from __future__ import annotations


class AIAgentError(Exception):
    """Base class for everything this SDK raises."""


class ConnectionFailed(AIAgentError):
    """The request never produced an HTTP response (network, DNS, timeout)."""


class APIError(AIAgentError):
    def __init__(self, status: int, code: str, message: str, *, retry_after: float | None = None,
                 request_id: str | None = None):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after
        self.request_id = request_id


class AuthenticationError(APIError): ...      # 401: missing/invalid/expired/revoked key
class PermissionDeniedError(APIError): ...    # 403: key lacks the scope, or endpoint closed to keys
class NotFoundError(APIError): ...            # 404
class ConflictError(APIError): ...            # 409
class ValidationError(APIError): ...          # 400 / 422
class QuotaExceededError(APIError): ...       # 402 / 429 with a quota code
class RateLimitError(APIError): ...           # 429
class ServerError(APIError): ...              # 5xx


def error_for(status: int, code: str, message: str, **kw) -> APIError:
    if status == 401:
        cls = AuthenticationError
    elif status == 403:
        cls = PermissionDeniedError
    elif status == 404:
        cls = NotFoundError
    elif status == 409:
        cls = ConflictError
    elif status in (400, 413, 422):
        cls = ValidationError
    elif status == 429:
        cls = QuotaExceededError if "quota" in code.lower() else RateLimitError
    elif status >= 500:
        cls = ServerError
    else:
        cls = APIError
    return cls(status, code, message, **kw)

from app.core.exceptions import ProviderError, ProviderTimeoutError

__all__ = ["ProviderError", "ProviderTimeoutError", "ProviderRateLimitError", "ProviderCircuitOpenError"]


class ProviderRateLimitError(ProviderError):
    error_code = "provider_rate_limited"


class ProviderCircuitOpenError(ProviderRateLimitError):
    """The provider circuit is open: the call was not attempted. Subclasses the
    rate-limit error so every existing retry policy (Celery backoff, model
    fallback) treats it as a transient, retryable condition."""

    error_code = "provider_circuit_open"

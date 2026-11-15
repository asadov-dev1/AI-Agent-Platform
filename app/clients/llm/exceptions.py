from app.core.exceptions import ProviderError, ProviderTimeoutError

__all__ = ["ProviderError", "ProviderTimeoutError", "ProviderRateLimitError"]


class ProviderRateLimitError(ProviderError):
    error_code = "provider_rate_limited"

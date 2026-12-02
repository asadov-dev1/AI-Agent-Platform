"""Centralized application exception hierarchy.

Every predictable failure mode in the system raises one of these, so
the API layer maps them to consistent, safe HTTP responses in exactly
one place (api/middleware/error_handling.py) instead of scattering
try/except blocks with ad hoc status codes across routes.
"""


class AppError(Exception):
    """Base class for all application-raised errors."""

    status_code: int = 500
    error_code: str = "internal_error"

    def __init__(self, message: str = "Internal error"):
        self.message = message
        super().__init__(message)


class ValidationAppError(AppError):
    status_code = 422
    error_code = "validation_error"


class AuthenticationError(AppError):
    status_code = 401
    error_code = "authentication_error"


class TokenReuseDetectedError(AuthenticationError):
    """A single-use refresh token was presented again (or two requests raced
    to use it). Still a plain 401 to the client; it is a distinct type so the
    API layer knows the family revocation the service just made must be
    COMMITTED even though the request fails -- see routes/auth.py."""

    def __init__(self, message: str = "Refresh token reuse detected; all sessions revoked"):
        super().__init__(message)


class AuthorizationError(AppError):
    status_code = 403
    error_code = "authorization_error"


class NotFoundError(AppError):
    status_code = 404
    error_code = "not_found"


class ConflictError(AppError):
    status_code = 409
    error_code = "conflict"


class UsernameTakenError(ConflictError):
    """The username is already registered. Raised both by the service's
    pre-check and by the repository when the database's unique index
    rejects the INSERT (the authoritative check, which closes the
    check-then-insert race between concurrent registrations)."""

    def __init__(self, message: str = "Username is already taken"):
        super().__init__(message)


class RateLimitExceededError(AppError):
    status_code = 429
    error_code = "rate_limited"

    def __init__(self, message: str = "Rate limit exceeded", retry_after_seconds: float | None = None):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class QuotaExceededError(AppError):
    """A usage quota (app/services/quota_service.py) is exhausted. 429
    like a rate limit, but with its own error code: retrying in a few
    seconds will not help, the quota resets with its calendar window."""

    status_code = 429
    error_code = "quota_exceeded"

    def __init__(self, message: str = "Usage quota exceeded", limit: str | None = None):
        super().__init__(message)
        self.limit = limit


class PayloadTooLargeError(AppError):
    status_code = 413
    error_code = "payload_too_large"


class UnsupportedMediaTypeError(AppError):
    status_code = 415
    error_code = "unsupported_media_type"


class ProviderError(AppError):
    """LLM / external provider failure."""

    status_code = 502
    error_code = "provider_error"


class ProviderTimeoutError(ProviderError):
    error_code = "provider_timeout"


class DatabaseUnavailableError(AppError):
    status_code = 503
    error_code = "database_unavailable"


class PasswordChangeRequiredError(AuthorizationError):
    """The account must replace its password (first super-admin login or
    an administrator-forced reset) before any other API call."""

    error_code = "password_change_required"


class MaintenanceModeError(AppError):
    status_code = 503
    error_code = "maintenance_mode"


class FeatureDisabledError(AppError):
    status_code = 403
    error_code = "feature_disabled"


class MfaRequiredError(AuthorizationError):
    """The organization requires a second factor the caller has not enrolled."""

    error_code = "mfa_required"


class MfaCodeRequiredError(AuthenticationError):
    """Password was correct but the account has a second factor: the
    client must resubmit the login with ``mfa_code``."""

    error_code = "mfa_code_required"

    def __init__(self, message: str = "A verification code is required to sign in."):
        super().__init__(message)


class SessionPolicyExpiredError(AuthenticationError):
    """The session outlived an organization's maximum session age."""

    error_code = "session_expired_by_policy"

    def __init__(self, message: str = "Your session expired under your organization's security policy. Sign in again."):
        super().__init__(message)


class PaymentRequiredError(AppError):
    """The action needs a paid plan / purchase the caller does not have."""

    status_code = 402
    error_code = "payment_required"


class PaymentsUnavailableError(AppError):
    """Billing is not enabled on this deployment (BILLING_PROVIDER=disabled)."""

    status_code = 503
    error_code = "payments_unavailable"

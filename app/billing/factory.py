from app.billing.base import PaymentProvider
from app.core.exceptions import PaymentsUnavailableError
from app.core.config import Settings


def get_provider(settings: Settings) -> PaymentProvider:
    """The configured provider; raises PaymentProviderError (503-style
    'not available') when billing is disabled."""
    mode = settings.billing_provider
    if mode == "stripe":
        from app.billing.stripe_provider import StripeProvider

        return StripeProvider(settings)
    if mode == "test":
        from app.billing.test_provider import TestProvider

        return TestProvider(settings)
    raise PaymentsUnavailableError("Payments are not enabled on this deployment")


def provider_for(settings: Settings, name: str) -> PaymentProvider:
    """The provider a stored record belongs to (webhook route / lifecycle)."""
    if name != settings.billing_provider:
        raise PaymentsUnavailableError("Payments are not enabled on this deployment")
    return get_provider(settings)

"""Shared fixtures/helpers for the Phase 13 (organization) tests."""
import pytest

from app.api.dependencies import rate_limit

ORG = "/api/v1/organizations"


@pytest.fixture
def relaxed_auth_rate_limits(monkeypatch):
    """The production register/login buckets (5/min/IP) allow only ~2
    users per test. Org tests need many accounts, so those two buckets are
    lifted here; every other bucket stays real."""
    real = rate_limit._check_bucket

    async def check(redis, key, limit, refill):
        if any(f":{scope}:" in key for scope in ("register", "login", "sso_start", "sso_callback")):
            return True, 0.0
        return await real(redis, key, limit, refill)

    monkeypatch.setattr(rate_limit, "_check_bucket", check)

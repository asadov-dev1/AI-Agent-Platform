"""Phase 15: deployment env validation blocks unsafe configs and never echoes secrets."""
import importlib.util
import secrets
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("validate_env", Path(__file__).resolve().parents[2] / "scripts" / "validate_env.py")
ve = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ve)


def good(**over):
    base = {
        "ENVIRONMENT": "production", "APP_SECRET_KEY": secrets.token_urlsafe(48), "POSTGRES_USER": "aiagent",
        "POSTGRES_PASSWORD": secrets.token_urlsafe(24), "POSTGRES_DB": "aiagent", "OPENROUTER_API_KEY": "sk-or-" + secrets.token_hex(16),
        "DATABASE_URL": "postgresql+asyncpg://aiagent:pw@postgres:5432/aiagent", "REDIS_URL": "redis://redis:6379/0",
        "CELERY_BROKER_URL": "redis://redis:6379/1", "CORS_ALLOWED_ORIGINS": "https://app.example.org",
        "TRUSTED_HOSTS": "api.example.org", "METRICS_TOKEN": secrets.token_urlsafe(32),
        "ALERT_WEBHOOK_URL": "https://alerts.example.org/h", "ALERT_WEBHOOK_SECRET": secrets.token_urlsafe(32),
        "BACKUP_STATUS_FILE": "/backups/backup_status.json", "FILE_STORAGE_ROOT": "/var/lib/ai-agent/files",
    }
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


def test_good_production_config_passes():
    errors, warnings = ve.validate(good(), "production")
    assert errors == [], errors


@pytest.mark.parametrize("override,needle", [
    ({"APP_SECRET_KEY": "changeme-generate-a-real-random-secret-xxxxx"}, "APP_SECRET_KEY"),
    ({"APP_SECRET_KEY": "short"}, "APP_SECRET_KEY"),
    ({"POSTGRES_PASSWORD": "changeme-generate-a-real-random-password"}, "POSTGRES_PASSWORD"),
    ({"ENVIRONMENT": "development"}, "ENVIRONMENT"),
    ({"CORS_ALLOWED_ORIGINS": "*"}, "CORS"),
    ({"CORS_ALLOWED_ORIGINS": "http://app.example.org"}, "https"),
    ({"TRUSTED_HOSTS": ""}, "TRUSTED_HOSTS"),
    ({"BILLING_PROVIDER": "test"}, "BILLING_PROVIDER"),
    ({"ALERT_WEBHOOK_URL": "http://insecure.example.org/h"}, "https"),
    ({"METRICS_TOKEN": "tooshort"}, "METRICS_TOKEN"),
    ({"QUEUE_CONTROL": "control"}, "SCALE_OVERLAY"),
    ({"POSTGRES_USER": None}, "POSTGRES_USER"),
])
def test_unsafe_configs_are_blocked(override, needle):
    errors, _ = ve.validate(good(**override), "production")
    assert any(needle in e for e in errors), errors


def test_scale_overlay_acknowledgement_unblocks_queue_split():
    errors, _ = ve.validate(good(QUEUE_CONTROL="control", QUEUE_JOBS="jobs", QUEUE_BILLING="billing", SCALE_OVERLAY="1"), "production")
    assert errors == []


def test_secret_reuse_and_staging_live_key_are_blocked():
    shared = secrets.token_urlsafe(40)
    errors, _ = ve.validate(good(APP_SECRET_KEY=shared, METRICS_TOKEN=shared), "production")
    assert any("different values" in e for e in errors)
    errors, _ = ve.validate(good(ENVIRONMENT="staging", BILLING_PROVIDER="stripe", STRIPE_SECRET_KEY="sk_live_" + "a" * 30,
                                 STRIPE_WEBHOOK_SECRET="whsec_" + "b" * 30), "staging")
    assert any("LIVE" in e for e in errors)


def test_findings_never_contain_secret_values():
    cfg = good(APP_SECRET_KEY="changeme-" + "Z" * 40, OPENROUTER_API_KEY="sk-or-leakcheck-0123456789")
    errors, warnings = ve.validate(cfg, "production")
    text = "\n".join(errors + warnings)
    assert "Z" * 10 not in text and "leakcheck" not in text


def test_pydantic_errors_report_field_names_not_values():
    errors, _ = ve.validate(good(DB_POOL_SIZE="not-a-number-SECRETLEAK"), "production")
    joined = "\n".join(errors)
    assert "DB_POOL_SIZE" in joined and "SECRETLEAK" not in joined

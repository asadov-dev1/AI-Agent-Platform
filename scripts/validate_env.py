#!/usr/bin/env python3
"""Deployment secrets & configuration validation (run BEFORE every rollout).

    scripts/validate_env.py [--env-file .env.production] [--environment staging|production]

Loads ONLY the given env file (the calling shell's environment is ignored, so a
stray exported variable cannot mask a missing value), builds the platform's
real Settings object -- running the same startup validators the API/worker run,
so there is one source of truth -- and then adds deploy-level checks the
application cannot make about itself (compose-only variables, placeholder
credentials, scheme/host hygiene). Never prints a secret value; findings name
the variable only. Exit 0 = deployable, 1 = at least one blocking finding.
"""
import argparse
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PLACEHOLDER = re.compile(r"(change.?me|example|placeholder|your[-_]|xxxx|todo|password123|secret123|test[-_]?key)", re.IGNORECASE)
# Compose interpolates these (required there); the app itself never reads them.
COMPOSE_REQUIRED = ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
SECRETS = {  # name -> minimum length
    "APP_SECRET_KEY": 32, "POSTGRES_PASSWORD": 16, "OPENROUTER_API_KEY": 16, "METRICS_TOKEN": 24,
    "ALERT_WEBHOOK_SECRET": 24, "STRIPE_SECRET_KEY": 16, "STRIPE_WEBHOOK_SECRET": 16,
}


def load_env(path: Path) -> dict[str, str]:
    from dotenv import dotenv_values

    return {k: v for k, v in dotenv_values(path).items() if v is not None}


def validate(values: dict[str, str], environment: str) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    prod_like = environment in ("production", "staging")

    if values.get("ENVIRONMENT", "") != environment:
        errors.append(f"ENVIRONMENT must be '{environment}' (found '{values.get('ENVIRONMENT', '')}')")
    for key in COMPOSE_REQUIRED:
        if not values.get(key):
            errors.append(f"{key} is required (docker compose interpolates it)")
    for key, minimum in SECRETS.items():
        v = values.get(key, "")
        if not v:
            continue
        if len(v) < minimum:
            errors.append(f"{key} is shorter than {minimum} characters")
        if PLACEHOLDER.search(v):
            errors.append(f"{key} looks like a placeholder/example value")
    if not values.get("OPENROUTER_API_KEY"):
        errors.append("OPENROUTER_API_KEY is required")
    if len({values.get("APP_SECRET_KEY"), values.get("METRICS_TOKEN"), values.get("ALERT_WEBHOOK_SECRET")} - {None, ""}) < \
            len([v for v in (values.get("APP_SECRET_KEY"), values.get("METRICS_TOKEN"), values.get("ALERT_WEBHOOK_SECRET")) if v]):
        errors.append("APP_SECRET_KEY / METRICS_TOKEN / ALERT_WEBHOOK_SECRET must all be different values")

    if prod_like:
        origins = [o.strip() for o in values.get("CORS_ALLOWED_ORIGINS", "").split(",") if o.strip()]
        if not origins:
            errors.append("CORS_ALLOWED_ORIGINS must list the real frontend origin(s)")
        for origin in origins:
            parsed = urlparse(origin)
            if origin == "*" or not parsed.hostname:
                errors.append("CORS_ALLOWED_ORIGINS must not contain a wildcard or malformed origin")
            elif parsed.scheme != "https" and parsed.hostname not in ("localhost", "127.0.0.1"):
                errors.append(f"CORS origin {parsed.hostname} must use https")
        if not values.get("TRUSTED_HOSTS", "").strip():
            errors.append("TRUSTED_HOSTS must be set")
        if values.get("BILLING_PROVIDER", "disabled") == "test":
            errors.append("BILLING_PROVIDER=test is not allowed outside development")
        if values.get("BILLING_PROVIDER") == "stripe":
            key = values.get("STRIPE_SECRET_KEY", "")
            if environment == "staging" and key.startswith("sk_live_"):
                errors.append("staging must not use a LIVE Stripe key")
            if environment == "production" and key.startswith("sk_test_"):
                warnings.append("production is configured with a TEST Stripe key")
        if not values.get("METRICS_TOKEN"):
            warnings.append("METRICS_TOKEN is empty: /metrics is disabled and Prometheus cannot scrape")
        if not values.get("ALERT_WEBHOOK_URL"):
            warnings.append("ALERT_WEBHOOK_URL is empty: alerts are only logged and stored, nobody is notified")
        url = values.get("ALERT_WEBHOOK_URL", "")
        if url and not url.lower().startswith("https://"):
            errors.append("ALERT_WEBHOOK_URL must use https://")
        if not values.get("BACKUP_STATUS_FILE"):
            warnings.append("BACKUP_STATUS_FILE is empty: backup freshness is not monitored")
        for key in ("DATABASE_URL", "REDIS_URL", "CELERY_BROKER_URL"):
            if re.search(r"@(localhost|127\.0\.0\.1)[:/]", values.get(key, "")):
                warnings.append(f"{key} points at localhost (compose overrides it; confirm this is a native deployment)")

    queues = {values.get(k, "chat") for k in ("QUEUE_CONTROL", "QUEUE_JOBS", "QUEUE_BILLING")}
    if queues != {"chat"} and values.get("SCALE_OVERLAY") != "1":
        errors.append("QUEUE_* are non-default but SCALE_OVERLAY=1 is not set: without docker-compose.scale.yml "
                      "those queues would have NO consumers and work would never run")

    # The application's own startup validators (the same ones the API/worker run).
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update({k: v for k, v in values.items()})
    try:
        from app.core.config import Settings, ensure_safe_for_production, ensure_valid_runtime_config

        settings = Settings(_env_file=None)
        ensure_valid_runtime_config(settings)
        ensure_safe_for_production(settings)
    except Exception as exc:
        from pydantic import ValidationError

        if isinstance(exc, ValidationError):
            # pydantic's message echoes the offending INPUT -- report field names only.
            for item in exc.errors():
                errors.append(f"invalid value for {'.'.join(str(p) for p in item['loc']).upper()} ({item['type']})")
        else:  # our own startup validators: messages carry no values
            errors.append(f"application config rejected: {type(exc).__name__}: {str(exc)[:300]}")
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return errors, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--environment", default="production", choices=["development", "staging", "production"])
    args = parser.parse_args()
    path = Path(args.env_file)
    if not path.is_file():
        print(f"FAIL  env file not found: {path}", file=sys.stderr)
        return 1
    if path.stat().st_mode & 0o044:
        print(f"WARN  {path} is readable by group/others (chmod 600)")
    errors, warnings = validate(load_env(path), args.environment)
    for w in warnings:
        print(f"WARN  {w}")
    for e in errors:
        print(f"FAIL  {e}")
    print(f"env validation ({args.environment}): {len(errors)} blocking, {len(warnings)} warning(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())

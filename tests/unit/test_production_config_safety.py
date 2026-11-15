import pytest

from app.core.config import Settings, ensure_safe_for_production, get_settings

STRONG_SECRET = "k3Jx9mQ2vL8nR5tY7wZ1aB4cD6eF0gH3iJ5kL7mN9pQ"  # 43 chars


def _settings(environment: str, secret: str) -> Settings:
    return Settings(
        _env_file=None,
        environment=environment,
        app_secret_key=secret,
        database_url="postgresql+asyncpg://u:very-private-db-password@h/db",
        redis_url="redis://localhost:6379/0",
        celery_broker_url="redis://localhost:6379/1",
        openrouter_api_key="sk-or-very-private-api-key",
    )


@pytest.mark.parametrize(
    "secret",
    [
        "changeme-generate-a-real-random-secret",  # the .env.example placeholder, 38 chars
        "ChangeMe-" + "x" * 40,  # placeholder prefix, case-insensitive, long enough
        "short",
        "a" * 31,  # one char under the minimum
        "",
    ],
)
def test_production_refuses_weak_or_placeholder_secret(secret):
    with pytest.raises(RuntimeError, match="APP_SECRET_KEY"):
        ensure_safe_for_production(_settings("production", secret))


def test_production_accepts_a_strong_secret():
    # Production requires TRUSTED_HOSTS to be set
    settings = _settings("production", STRONG_SECRET)
    settings.trusted_hosts = "api.example.com"
    ensure_safe_for_production(settings)
    
    settings = _settings("production", "x" * 32)  # exactly the minimum
    settings.trusted_hosts = "api.example.com"
    ensure_safe_for_production(settings)


@pytest.mark.parametrize("environment", ["development", "test", "staging"])
def test_non_production_environments_are_not_blocked(environment):
    ensure_safe_for_production(_settings(environment, "changeme-dev"))


def test_the_error_never_contains_any_secret_value():
    settings = _settings("production", "changeme-weak")
    with pytest.raises(RuntimeError) as exc_info:
        ensure_safe_for_production(settings)

    message = str(exc_info.value)
    for private in ("changeme-weak", "very-private-db-password", "very-private-api-key"):
        assert private not in message


@pytest.mark.parametrize(
    "field,expected",
    [
        ("rate_limit_login_per_minute", 5),
        ("rate_limit_chat_per_minute", 20),
        ("rate_limit_conversation_create_per_minute", 30),
        ("rate_limit_workspace_create_per_minute", 10),
        ("rate_limit_project_create_per_minute", 20),
        ("rate_limit_sandbox_create_per_minute", 10),
    ],
)
def test_rate_limit_defaults_are_valid_integers_when_unset(field, expected):
    """Unset rate-limit env vars must resolve to valid integer defaults,
    never empty strings. This prevents Pydantic ValidationError at startup
    (ExitCode=2) when docker-compose interpolates unset variables as blank."""
    settings = _settings("development", STRONG_SECRET)
    actual = getattr(settings, field)
    assert isinstance(actual, int), f"{field} must be int, got {type(actual).__name__}: {actual!r}"
    assert actual == expected, f"{field} must be {expected}, got {actual}"


def test_get_settings_enforces_the_check_at_the_real_entry_point(monkeypatch):
    """All processes obtain settings through get_settings(); the check must
    be wired in there, not merely exist as an unused function."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("TRUSTED_HOSTS", "api.example.com,www.example.com")
    monkeypatch.setenv("APP_SECRET_KEY", "changeme-generate-a-real-random-secret")
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="APP_SECRET_KEY"):
            get_settings()
        monkeypatch.setenv("APP_SECRET_KEY", STRONG_SECRET)
        get_settings.cache_clear()
        assert get_settings().app_secret_key == STRONG_SECRET
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.parametrize("spelling", ["Production", "PRODUCTION", " production ", "production\t"])
def test_production_is_recognized_regardless_of_case_and_whitespace(spelling):
    """Every production safeguard keys off is_production. A differently-cased
    value in .env must not silently turn all of them off."""
    settings = _settings(spelling, "changeme-generate-a-real-random-secret")

    assert settings.is_production is True
    with pytest.raises(RuntimeError, match="APP_SECRET_KEY"):
        ensure_safe_for_production(settings)


@pytest.mark.parametrize("environment", ["development", "staging", "test", "prod", ""])
def test_only_the_word_production_means_production(environment):
    """Documented, deliberate: no guessing that 'prod' is production."""
    assert _settings(environment, "short").is_production is False


@pytest.mark.parametrize("algorithm", ["HS256", "HS384", "HS512"])
def test_hmac_jwt_algorithms_are_accepted(algorithm):
    settings = Settings(
        _env_file=None,
        jwt_algorithm=algorithm,
        app_secret_key=STRONG_SECRET,
        database_url="postgresql+asyncpg://u:p@h/db",
        redis_url="redis://localhost:6379/0",
        celery_broker_url="redis://localhost:6379/1",
        openrouter_api_key="k",
    )
    assert settings.jwt_algorithm == algorithm


@pytest.mark.parametrize("algorithm", ["ES256", "RS256", "none", "None", "", "garbage"])
def test_non_hmac_or_nonsense_jwt_algorithms_fail_at_startup(algorithm):
    """The signing key is a shared secret, so only HMAC algorithms can work.
    Anything else (including 'none') must be rejected when settings load."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            jwt_algorithm=algorithm,
            app_secret_key=STRONG_SECRET,
            database_url="postgresql+asyncpg://u:p@h/db",
            redis_url="redis://localhost:6379/0",
            celery_broker_url="redis://localhost:6379/1",
            openrouter_api_key="k",
        )

import io
import json
import logging

import pytest

from app.core.config import get_settings
from app.core.exceptions import TokenReuseDetectedError
from app.core.logging import JSONFormatter
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository
from app.services.authentication_service import AuthenticationService


@pytest.fixture
def log_lines():
    """Captures records from the whole `app` namespace through the REAL
    production formatter and returns them parsed."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JSONFormatter())
    app_logger = logging.getLogger("app")
    old_level = app_logger.level
    app_logger.addHandler(handler)
    app_logger.setLevel(logging.DEBUG)
    try:
        yield lambda: [json.loads(line) for line in stream.getvalue().splitlines() if line]
    finally:
        app_logger.removeHandler(handler)
        app_logger.setLevel(old_level)


def _record(**extra) -> dict:
    logger = logging.getLogger("app.test_formatter")
    record = logger.makeRecord("app.test_formatter", logging.INFO, __file__, 1, "an event", (), None, extra=extra)
    return json.loads(JSONFormatter().format(record))


def test_extra_fields_are_emitted():
    out = _record(user_id=7, token_family_id="fam-1", path="/api/v1/x")

    assert out["user_id"] == 7
    assert out["token_family_id"] == "fam-1"
    assert out["path"] == "/api/v1/x"
    assert out["message"] == "an event"


def test_a_record_without_extras_keeps_exactly_the_original_envelope():
    out = _record()

    assert set(out) == {"timestamp", "level", "logger", "message", "request_id"}


def test_extra_cannot_overwrite_the_log_envelope():
    """A caller-controlled value named like an envelope field must not be
    able to forge the level / request id of the line."""
    out = _record(level="DEBUG", request_id="forged", logger="evil", timestamp="1970")

    assert out["level"] == "INFO"
    assert out["request_id"] == "-"
    assert out["logger"] == "app.test_formatter"
    assert out["extra_level"] == "DEBUG"
    assert out["extra_request_id"] == "forged"


def test_unserializable_extra_values_do_not_break_logging():
    out = _record(blob=object(), items={1, 2})

    assert out["blob"].startswith("<object object")
    assert "items" in out


@pytest.mark.asyncio
async def test_token_replay_alarm_carries_the_user_and_family(db_session, log_lines):
    service = AuthenticationService(UserRepository(db_session), RefreshTokenRepository(db_session), get_settings())
    await service.register("log_replay_user", "hunter22222")
    await db_session.commit()
    _, first_refresh = await service.login("log_replay_user", "hunter22222")
    await service.refresh(first_refresh)
    await db_session.commit()

    with pytest.raises(TokenReuseDetectedError):
        await service.refresh(first_refresh)  # replay of the already-rotated token

    alarm = next(r for r in log_lines() if r["message"] == "refresh_token_replay_detected_revoking_family")
    assert isinstance(alarm["user_id"], int)
    assert alarm["token_family_id"]
    assert first_refresh not in json.dumps(alarm)  # identifiers only, never the token


@pytest.mark.asyncio
async def test_failed_login_does_not_log_the_submitted_username(db_session, log_lines):
    """The submitted 'username' on a failed login frequently is a mistyped
    password; once extras are emitted it must not be among them."""
    service = AuthenticationService(UserRepository(db_session), RefreshTokenRepository(db_session), get_settings())
    marker = "Tr0ub4dor&3-typed-into-the-wrong-box"

    with pytest.raises(Exception):
        await service.login(marker, "whatever")

    lines = log_lines()
    assert any(r["message"] == "login_failed_invalid_credentials" for r in lines)
    assert marker not in json.dumps(lines)

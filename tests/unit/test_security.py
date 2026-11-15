import time

import pytest
from jose import jwt

from app.core.config import get_settings
from app.core.exceptions import AuthenticationError
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)


def test_password_hash_and_verify_roundtrip():
    hashed = hash_password("correct-horse-battery-staple")
    assert verify_password("correct-horse-battery-staple", hashed) is True


def test_password_verify_rejects_wrong_password():
    hashed = hash_password("correct-horse-battery-staple")
    assert verify_password("wrong-password", hashed) is False


def test_password_hash_is_not_plaintext():
    hashed = hash_password("mypassword")
    assert hashed != "mypassword"
    assert hashed.startswith("$argon2")


def test_jwt_roundtrip_returns_correct_user_id():
    settings = get_settings()
    token = create_access_token(user_id=42, settings=settings)
    decoded = decode_access_token(token, settings)
    assert decoded.user_id == 42
    assert decoded.jti  # a unique token id must be present for revocation


def test_jwt_rejects_tampered_token():
    settings = get_settings()
    token = create_access_token(user_id=1, settings=settings)
    tampered = token[:-4] + "abcd"
    with pytest.raises(AuthenticationError):
        decode_access_token(tampered, settings)


def test_jwt_rejects_wrong_secret():
    settings = get_settings()
    bad_token = jwt.encode(
        {"sub": "1", "iat": time.time(), "exp": time.time() + 60, "iss": "ai-agent-platform"},
        "wrong-secret-entirely",
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(AuthenticationError):
        decode_access_token(bad_token, settings)


def test_jwt_rejects_expired_token():
    settings = get_settings()
    expired_token = jwt.encode(
        {
            "sub": "1",
            "iat": time.time() - 120,
            "exp": time.time() - 60,
            "iss": "ai-agent-platform",
        },
        settings.app_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(AuthenticationError):
        decode_access_token(expired_token, settings)

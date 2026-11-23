import time

import pytest
import jwt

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


# ----- Negative / regression tests for the PyJWT-based verifier -------------

import base64  # noqa: E402
import json  # noqa: E402
import uuid  # noqa: E402

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec, rsa  # noqa: E402


def _claims(**overrides):
    now = int(time.time())
    claims = {"sub": "7", "jti": str(uuid.uuid4()), "iat": now, "exp": now + 60, "iss": "ai-agent-platform"}
    claims.update(overrides)
    return {k: v for k, v in claims.items() if v is not None}


def _sign(claims, key=None, algorithm=None, headers=None):
    settings = get_settings()
    return jwt.encode(claims, key or settings.app_secret_key,
                      algorithm=algorithm or settings.jwt_algorithm, headers=headers)


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


def test_valid_hand_signed_token_is_accepted():
    decoded = decode_access_token(_sign(_claims(did=3, sid="fam")), get_settings())
    assert (decoded.user_id, decoded.device_id, decoded.session_id) == (7, 3, "fam")


def test_unsigned_alg_none_token_is_rejected():
    unsigned = f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(_claims())}."
    with pytest.raises(AuthenticationError):
        decode_access_token(unsigned, get_settings())


@pytest.mark.parametrize("alg", ["HS384", "HS512"])
def test_other_hmac_algorithm_with_the_right_secret_is_rejected(alg):
    with pytest.raises(AuthenticationError):
        decode_access_token(_sign(_claims(), algorithm=alg), get_settings())


def test_rs256_token_is_rejected_algorithm_confusion():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    with pytest.raises(AuthenticationError):
        decode_access_token(_sign(_claims(), key=pem, algorithm="RS256"), get_settings())


def test_es256_token_is_rejected():
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    with pytest.raises(AuthenticationError):
        decode_access_token(_sign(_claims(), key=pem, algorithm="ES256"), get_settings())


def test_header_alg_swapped_on_a_valid_signature_is_rejected():
    token = create_access_token(user_id=1, settings=get_settings())
    _, payload, sig = token.split(".")
    forged = f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{payload}.{sig}"
    with pytest.raises(AuthenticationError):
        decode_access_token(forged, get_settings())


@pytest.mark.parametrize("missing", ["sub", "jti", "exp", "iat", "iss"])
def test_token_missing_a_required_claim_is_rejected(missing):
    with pytest.raises(AuthenticationError):
        decode_access_token(_sign(_claims(**{missing: None})), get_settings())


@pytest.mark.parametrize("overrides", [
    {"iss": "someone-else"},
    {"aud": "another-service"},  # minted for another audience/purpose
    {"sub": "not-a-number"},
    {"sub": 7},  # non-string subject
    {"jti": 123},
    {"jti": ""},
    {"did": "3"},
    {"did": True},
    {"sid": 5},
    {"exp": "tomorrow"},
    {"iat": int(time.time()) + 3600},  # issued in the future
])
def test_token_with_malformed_or_foreign_claims_is_rejected(overrides):
    with pytest.raises(AuthenticationError):
        decode_access_token(_sign(_claims(**overrides)), get_settings())


@pytest.mark.parametrize("garbage", ["", "abc", "a.b", "a.b.c", "....", "eyJhbGciOiJIUzI1NiJ9.e30"])
def test_structurally_malformed_tokens_raise_authentication_error(garbage):
    with pytest.raises(AuthenticationError):
        decode_access_token(garbage, get_settings())


def test_expired_token_reports_expiry_only_after_the_signature_verified():
    settings = get_settings()
    expired = _claims(iat=int(time.time()) - 120, exp=int(time.time()) - 60)
    with pytest.raises(AuthenticationError, match="expired"):
        decode_access_token(_sign(expired), settings)
    # An expired token with a bad signature is "invalid", never "expired".
    with pytest.raises(AuthenticationError, match="Invalid token"):
        decode_access_token(_sign(expired, key="x" * 64), settings)


def test_previous_rotation_key_still_verifies_and_unknown_key_does_not(monkeypatch):
    settings = get_settings()
    old_key = "previous-key-" + "p" * 40
    token = _sign(_claims(), key=old_key)
    with pytest.raises(AuthenticationError):
        decode_access_token(token, settings)
    monkeypatch.setattr(settings, "app_secret_key_previous", old_key)
    assert decode_access_token(token, settings).user_id == 7


def test_token_issued_by_previous_jwt_library_layout_still_verifies():
    # python-jose emitted {"alg","typ"} headers and integer iat/exp: unchanged
    # claims mean tokens issued before the library swap remain valid until expiry.
    settings = get_settings()
    import hmac, hashlib  # noqa: E401
    header = _b64({"alg": "HS256", "typ": "JWT"})
    body = _b64(_claims(did=None))
    if settings.jwt_algorithm != "HS256":
        pytest.skip("layout check is for the HS256 default")
    sig = base64.urlsafe_b64encode(
        hmac.new(settings.app_secret_key.encode(), f"{header}.{body}".encode(), hashlib.sha256).digest()
    ).rstrip(b"=").decode()
    assert decode_access_token(f"{header}.{body}.{sig}", settings).user_id == 7

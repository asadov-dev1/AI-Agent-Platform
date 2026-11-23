"""The single source of truth for password hashing and JWT handling.

No other module should encode/decode JWTs or hash passwords directly.
"""
import asyncio
import hashlib
import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHash
import jwt

from app.core.config import Settings
from app.core.exceptions import AuthenticationError

_hasher = PasswordHasher()
_ISSUER = "ai-agent-platform"


@dataclass
class DecodedToken:
    user_id: int
    jti: str
    expires_at: datetime
    device_id: int | None = None  # set when the session is bound to a device
    session_id: str | None = None  # refresh-token family; lets a session revocation kill access tokens


def hash_password(plain_password: str) -> str:
    return _hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHash):
        return False


# Argon2 is deliberately expensive: ~190 ms of CPU and 64 MiB of memory per
# hash. Called inline from an async handler it freezes the WHOLE event loop
# for that long (every other request, health check and SSE stream stalls),
# so a handful of concurrent logins from different IPs -- which the per-IP
# rate limit cannot see as related -- is enough to saturate a worker. The
# async variants below run the work on a small DEDICATED pool instead:
#   * the loop stays responsive (measured stall: ~190 ms -> ~7 ms), and
#   * the pool size caps concurrent hashes, hence peak memory
#     (_PASSWORD_HASH_THREADS x 64 MiB). The default executor would let that
#     grow with its size, trading a CPU problem for a memory one.
# argon2-cffi releases the GIL while hashing, so the threads run in parallel.
_PASSWORD_HASH_THREADS = 4
_password_executor = ThreadPoolExecutor(
    max_workers=_PASSWORD_HASH_THREADS, thread_name_prefix="password-hash"
)


async def hash_password_async(plain_password: str) -> str:
    return await asyncio.get_running_loop().run_in_executor(
        _password_executor, hash_password, plain_password
    )


async def verify_password_async(plain_password: str, password_hash: str) -> bool:
    return await asyncio.get_running_loop().run_in_executor(
        _password_executor, verify_password, plain_password, password_hash
    )


def create_access_token(
    user_id: int, settings: Settings, device_id: int | None = None, session_id: str | None = None
) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "jti": str(uuid.uuid4()),  # unique per-token id -- required for
        # individual-token revocation (Sec. 12: "logout", "token
        # revocation") without needing a shared-secret rotation or an
        # allowlist of every valid token.
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expire_minutes),
        "iss": _ISSUER,
    }
    if device_id is not None:
        payload["did"] = device_id  # checked against the device row on every request
    if session_id is not None:
        payload["sid"] = session_id  # checked against the session-revocation list
    return jwt.encode(payload, settings.app_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str, settings: Settings) -> DecodedToken:
    """Decodes and validates a token's signature/expiry/issuer.

    Does NOT check revocation status -- that requires Redis, which
    this module deliberately has no dependency on (kept pure/testable
    without infrastructure). The caller (api/dependencies/auth.py)
    performs the revocation check using the returned jti.

    Raises AuthenticationError (never a bare/broad except) for every
    failure mode, so callers get one consistent, safe error type.
    """
    # Pin the header before any key is tried: only the configured HMAC
    # algorithm is ever accepted ("none", RS*/ES* and a different HS* are
    # refused outright, so there is no algorithm-confusion path), and an
    # access token never carries "aud" -- a token minted for another audience
    # or purpose is rejected rather than silently accepted.
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise AuthenticationError("Invalid token")
    if header.get("alg") != settings.jwt_algorithm:
        raise AuthenticationError("Invalid token")

    payload = None
    # Current key first; keys of an in-progress rotation (APP_SECRET_KEY_PREVIOUS)
    # still verify tokens issued before the switch. PyJWT checks expiry only
    # after the signature verified, so ExpiredSignatureError is conclusive.
    for key in settings.secret_key_ring():
        try:
            payload = jwt.decode(
                token, key, algorithms=[settings.jwt_algorithm], issuer=_ISSUER,
                options={"require": ["sub", "jti", "exp", "iat", "iss"], "verify_aud": True},
            )
            break
        except jwt.ExpiredSignatureError:
            raise AuthenticationError("Token has expired")
        except jwt.InvalidSignatureError:
            continue
        except jwt.PyJWTError:
            # Signature verified but a claim is wrong (issuer, audience,
            # missing/malformed claim, iat in the future): no other key changes that.
            raise AuthenticationError("Invalid token")
    if payload is None:
        raise AuthenticationError("Invalid token")

    subject = payload.get("sub")
    jti = payload.get("jti")
    exp = payload.get("exp")
    if not isinstance(subject, str) or not isinstance(jti, str) or not jti:
        raise AuthenticationError("Token missing required claims")

    try:
        user_id = int(subject)
    except (TypeError, ValueError):
        raise AuthenticationError("Invalid token subject")

    device_id = payload.get("did")
    if device_id is not None and (not isinstance(device_id, int) or isinstance(device_id, bool)):
        raise AuthenticationError("Invalid token device")

    session_id = payload.get("sid")
    if session_id is not None and not isinstance(session_id, str):
        raise AuthenticationError("Invalid token session")

    return DecodedToken(
        user_id=user_id, jti=jti, expires_at=datetime.fromtimestamp(exp, tz=timezone.utc),
        device_id=device_id, session_id=session_id,
    )


def generate_refresh_token() -> str:
    """High-entropy opaque token -- 256 bits, URL-safe. Not a JWT: a
    refresh token's only job is "prove you authenticated recently and
    get a new access token" -- it carries no claims worth encoding,
    and being opaque means it reveals nothing if intercepted (unlike a
    JWT, which is base64, not encrypted)."""
    return secrets.token_urlsafe(32)


def hash_refresh_token(raw_token: str) -> str:
    """SHA-256, not Argon2id: the input is already high-entropy random
    (not a human-chosen password), so a slow password-hashing KDF adds
    computational cost without a corresponding security benefit here
    -- the threat model is "don't store the raw token in the DB",
    which a fast cryptographic hash already satisfies."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

"""TOTP multi-factor authentication (RFC 6238; SHA-1, 6 digits, 30 s).

* The shared secret is stored Fernet-sealed under its own HKDF purpose.
* A time-step may be consumed once (atomic conditional UPDATE), so an
  observed code cannot be replayed inside its validity window.
* Ten single-use recovery codes are issued at enrolment; only their
  SHA-256 digests are stored (64 bits of entropy each).
* Enrolment is two-phase: ``setup`` stores a pending secret that does not
  protect the account until ``enable`` proves the authenticator works.
"""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from datetime import datetime, timezone
from urllib.parse import quote

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import AuthenticationError, AuthorizationError, ValidationAppError
from app.core.security import verify_password_async
from app.domain.users.models import User
from app.marketplace import secret_box
from app.repositories.organization_repository import MfaRepository, OrganizationRepository

PURPOSE = "mfa-totp-secret"
STEP_SECONDS = 30
DIGITS = 6
WINDOW = 1  # accept one step either side for clock drift
RECOVERY_CODES = 10
ISSUER = "AI Agent Platform"


def totp(secret_b32: str, step: int) -> str:
    key = base64.b32decode(secret_b32, casefold=True)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** DIGITS)
    return str(value).zfill(DIGITS)


def _hash_recovery(code: str) -> str:
    return hashlib.sha256(code.replace("-", "").lower().encode()).hexdigest()


class MfaService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._settings = settings or get_settings()
        self._repo = MfaRepository(session)
        self._orgs = OrganizationRepository(session)
        self._session = session

    async def status(self, user_id: int) -> dict:
        row = await self._repo.get(user_id)
        enabled = row is not None and row.enabled_at is not None
        return {
            "enabled": enabled,
            "pending_setup": row is not None and not enabled,
            "recovery_codes_remaining": len(row.recovery_code_hashes) if enabled else 0,
            "required_by_organization": bool(await self._orgs.user_orgs_requiring_mfa(user_id)),
        }

    async def begin_setup(self, user: User) -> dict:
        row = await self._repo.get(user.id)
        if row is not None and row.enabled_at is not None:
            raise ValidationAppError("Multi-factor authentication is already enabled")
        secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
        await self._repo.upsert_pending(
            user.id, secret_box.seal(self._settings, {"s": secret}, PURPOSE)
        )
        label = quote(f"{ISSUER}:{user.username}")
        return {
            "secret": secret,
            "otpauth_uri": f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}"
                           f"&algorithm=SHA1&digits={DIGITS}&period={STEP_SECONDS}",
        }

    def _secret(self, row) -> str:
        return secret_box.unseal(self._settings, row.secret_encrypted, PURPOSE)["s"]

    async def _check_code(self, user_id: int, row, code: str, now: float | None = None) -> bool:
        code = code.strip().replace(" ", "")
        if not (code.isascii() and code.isdigit() and len(code) == DIGITS):
            return False
        secret = self._secret(row)
        current = int((now if now is not None else time.time()) // STEP_SECONDS)
        for step in range(current - WINDOW, current + WINDOW + 1):
            if hmac.compare_digest(totp(secret, step), code):
                return await self._repo.claim_step(user_id, step)
        return False

    async def confirm_setup(self, user: User, code: str) -> list[str]:
        row = await self._repo.get(user.id)
        if row is None or row.enabled_at is not None:
            raise ValidationAppError("No multi-factor setup is in progress")
        if not await self._check_code(user.id, row, code):
            raise ValidationAppError("That code is not valid")
        plain = [f"{secrets.token_hex(4)}-{secrets.token_hex(4)}" for _ in range(RECOVERY_CODES)]
        row.enabled_at = datetime.now(timezone.utc)
        row.recovery_code_hashes = [_hash_recovery(c) for c in plain]
        await self._session.flush()
        return plain

    async def verify_login(self, user_id: int, code: str) -> bool:
        """TOTP code or an unused recovery code. False when the account
        has no active second factor is NOT possible here: callers only
        invoke this for accounts where ``is_enabled`` is true."""
        row = await self._repo.get(user_id)
        if row is None or row.enabled_at is None:
            return True
        if await self._check_code(user_id, row, code):
            return True
        digest = _hash_recovery(code.strip())
        if digest in (row.recovery_code_hashes or []):
            row.recovery_code_hashes = [h for h in row.recovery_code_hashes if h != digest]
            await self._session.flush()
            return True
        return False

    async def is_enabled(self, user_id: int) -> bool:
        row = await self._repo.get(user_id)
        return row is not None and row.enabled_at is not None

    async def disable(self, user: User, password: str, code: str) -> None:
        if not await verify_password_async(password, user.password_hash):
            raise AuthorizationError("Password confirmation failed")
        if await self._orgs.user_orgs_requiring_mfa(user.id):
            raise AuthorizationError("An organization you belong to requires multi-factor authentication")
        if not await self.verify_login(user.id, code):
            raise AuthenticationError("Invalid verification code")
        await self._repo.delete(user.id)

    async def regenerate_recovery_codes(self, user: User, code: str) -> list[str]:
        row = await self._repo.get(user.id)
        if row is None or row.enabled_at is None:
            raise ValidationAppError("Multi-factor authentication is not enabled")
        if not await self._check_code(user.id, row, code):
            raise AuthenticationError("Invalid verification code")
        plain = [f"{secrets.token_hex(4)}-{secrets.token_hex(4)}" for _ in range(RECOVERY_CODES)]
        row.recovery_code_hashes = [_hash_recovery(c) for c in plain]
        await self._session.flush()
        return plain

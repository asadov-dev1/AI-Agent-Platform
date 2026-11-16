import uuid
from datetime import datetime, timedelta, timezone

from app.core.config import Settings
from app.core.exceptions import AuthenticationError, MfaCodeRequiredError, TokenReuseDetectedError, UsernameTakenError, SessionPolicyExpiredError
from app.core.logging import get_logger
from app.schemas.devices import DeviceIdentity
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password_async,
    hash_refresh_token,
    verify_password_async,
)
from app.repositories.device_repository import DeviceRepository
from app.repositories.refresh_token_repository import RefreshTokenRepository
from app.repositories.user_repository import UserRepository

logger = get_logger(__name__)


class AuthenticationService:
    """Sole owner of registration/login/refresh business logic.

    Every security-sensitive outcome here is logged (Master Spec Sec.
    54: audit login, logout, and authentication failures). Usernames
    are logged, passwords/tokens never are -- these are structured
    JSON logs via the same request-ID-correlated logger as everything
    else, not a separate persisted audit table (no consumer yet needs
    to query historical auth events, so a table would be unjustified
    schema growth -- see the equivalent reasoning already applied to
    tool execution logging).
    """

    def __init__(
        self,
        user_repository: UserRepository,
        refresh_token_repository: RefreshTokenRepository,
        settings: Settings,
        device_repository: DeviceRepository | None = None,
        mfa_service=None,
        organization_repository=None,
    ):
        self._mfa = mfa_service
        self._orgs = organization_repository
        self._devices = device_repository
        self._users = user_repository
        self._refresh_tokens = refresh_token_repository
        self._settings = settings

    async def register(self, username: str, password: str) -> int:
        # Fast path for the common case (and it skips the expensive
        # password hash). It is NOT sufficient on its own: two concurrent
        # registrations can both pass it. The unique index, enforced in
        # UserRepository.create(), is the authoritative check.
        existing = await self._users.get_by_username(username)
        if existing is not None:
            logger.warning("registration_failed_duplicate_username", extra={"username": username})
            raise UsernameTakenError()

        try:
            user = await self._users.create(username, await hash_password_async(password))
        except UsernameTakenError:
            logger.warning("registration_failed_duplicate_username", extra={"username": username})
            raise
        logger.info("user_registered", extra={"username": username, "user_id": user.id})
        return user.id

    async def _issue_token_pair(
        self, user_id: int, token_family_id: str, device_id: int | None = None
    ) -> tuple[str, str]:
        access_token = create_access_token(user_id, self._settings, device_id, session_id=token_family_id)

        raw_refresh_token = generate_refresh_token()
        expires_at = datetime.now(timezone.utc) + timedelta(
            days=self._settings.refresh_token_expire_days
        )
        await self._refresh_tokens.create(
            user_id=user_id,
            token_hash=hash_refresh_token(raw_refresh_token),
            token_family_id=token_family_id,
            expires_at=expires_at,
            device_id=device_id,
        )
        return access_token, raw_refresh_token

    async def login(
        self, username: str, password: str, device: DeviceIdentity | None = None,
        mfa_code: str | None = None,
    ) -> tuple[str, str]:
        user = await self._users.get_by_username(username)
        if user is None or not await verify_password_async(password, user.password_hash):
            # Deliberately NOT logging the submitted username: on a failed login it is
            # untrusted input and routinely holds a mistyped password.
            logger.warning("login_failed_invalid_credentials")
            raise AuthenticationError("Invalid username or password")
        if not user.is_active:
            logger.warning("login_failed_inactive_account", extra={"user_id": user.id})
            raise AuthenticationError("Account is disabled")

        if self._mfa is not None and await self._mfa.is_enabled(user.id):
            if not mfa_code:
                raise MfaCodeRequiredError()
            if not await self._mfa.verify_login(user.id, mfa_code):
                logger.warning("login_failed_invalid_mfa_code", extra={"user_id": user.id})
                raise AuthenticationError("Invalid verification code")

        logger.info("login_succeeded", extra={"user_id": user.id})
        # A fresh login starts a NEW token family -- rotation chains
        # never merge across separate logins/devices.
        device_id = None
        if device is not None and self._devices is not None:
            # Fresh credentials prove ownership, so a previously revoked
            # installation may sign in again (and is un-revoked).
            registered = await self._devices.upsert(
                user.id, device.device_uid, name=device.name,
                platform=device.platform, app_version=device.app_version,
            )
            device_id = registered.id
        return await self._issue_token_pair(
            user.id, token_family_id=str(uuid.uuid4()), device_id=device_id
        )

    async def sign_in_verified_user(self, user_id: int) -> tuple[str, str]:
        """Starts a session for a user whose identity an external provider
        (organization SSO) has already verified. A fresh token family, like
        a password login."""
        user = await self._users.get_by_id(user_id)
        if user is None or not user.is_active:
            raise AuthenticationError("Account is disabled")
        logger.info("sso_login_succeeded", extra={"user_id": user.id})
        return await self._issue_token_pair(user.id, token_family_id=str(uuid.uuid4()))

    async def _reject_token_reuse(self, user_id: int, token_family_id: str) -> None:
        logger.warning(
            "refresh_token_replay_detected_revoking_family",
            extra={"user_id": user_id, "token_family_id": token_family_id},
        )
        await self._refresh_tokens.revoke_family(token_family_id)
        raise TokenReuseDetectedError()

    async def refresh(self, raw_refresh_token: str) -> tuple[str, str]:
        """Rotates a refresh token: validates it, issues a new access
        + refresh token pair in the same family, and invalidates the
        one just used (single-use rotation).

        If the presented token was already rotated (rotated_at is
        set), this is treated as a replay of a stolen token -- the
        entire family is revoked, forcing the legitimate user to log
        in again, rather than silently honoring what might be an
        attacker's request.
        """
        token_hash = hash_refresh_token(raw_refresh_token)
        stored = await self._refresh_tokens.get_by_hash(token_hash)

        if stored is None:
            logger.warning("refresh_token_not_found")
            raise AuthenticationError("Invalid refresh token")

        if stored.revoked_at is not None:
            logger.warning("refresh_token_reuse_of_revoked_token", extra={"user_id": stored.user_id})
            raise AuthenticationError("Refresh token has been revoked")

        if stored.rotated_at is not None:
            await self._reject_token_reuse(stored.user_id, stored.token_family_id)

        if stored.expires_at < datetime.now(timezone.utc):
            logger.warning("refresh_token_expired", extra={"user_id": stored.user_id})
            raise AuthenticationError("Refresh token has expired")

        user = await self._users.get_by_id(stored.user_id)
        if user is None or not user.is_active:
            logger.warning("refresh_token_user_inactive", extra={"user_id": stored.user_id})
            raise AuthenticationError("Account is inactive or does not exist")

        if self._orgs is not None:
            # Organization session policy: the strictest max age across the
            # user's active organizations bounds the whole refresh family,
            # measured from the original login (the family's first token).
            limit_hours = await self._orgs.min_session_age_hours(stored.user_id)
            if limit_hours is not None:
                started = await self._refresh_tokens.family_started_at(stored.token_family_id)
                if started is not None and started + timedelta(hours=limit_hours) < datetime.now(timezone.utc):
                    await self._refresh_tokens.revoke_family(stored.token_family_id)
                    logger.info("refresh_denied_org_session_limit", extra={"user_id": stored.user_id})
                    raise SessionPolicyExpiredError()

        if stored.device_id is not None and (
            self._devices is None or await self._devices.get_active_by_id(stored.device_id) is None
        ):
            # Defence in depth: revoking a device already revokes its
            # tokens, but never rotate a session whose device is gone.
            logger.warning("refresh_token_device_revoked", extra={"user_id": stored.user_id})
            await self._refresh_tokens.revoke_family(stored.token_family_id)
            raise AuthenticationError("This device has been revoked")

        # The atomic claim is what enforces single use. The checks above are
        # only an early exit: two concurrent requests can both pass them, but
        # only one can win the conditional UPDATE. A loser is indistinguishable
        # from a replay of a stolen token and is treated as one.
        if not await self._refresh_tokens.claim_for_rotation(stored.id):
            await self._reject_token_reuse(stored.user_id, stored.token_family_id)

        logger.info("refresh_token_rotated", extra={"user_id": user.id})
        return await self._issue_token_pair(
            user.id, token_family_id=stored.token_family_id, device_id=stored.device_id
        )

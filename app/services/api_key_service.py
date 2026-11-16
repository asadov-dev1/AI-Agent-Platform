"""Issuance, rotation and revocation of developer API keys.

Every state change is audited in the caller's transaction. Revocation is
immediate: authentication reads ``revoked_at`` from the database on every
request, so there is no cache to invalidate.
"""
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.api_keys import generate_api_key
from app.core.config import Settings
from app.core.exceptions import ConflictError, NotFoundError
from app.domain.developer.models import ApiKey
from app.repositories.api_key_repository import ApiKeyRepository
from app.schemas.developer import ApiKeyCreateRequest
from app.services.audit_service import AuditService


def key_status(key: ApiKey, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    if key.revoked_at is not None:
        return "revoked"
    if key.expires_at is not None and key.expires_at <= now:
        return "expired"
    return "active"


class ApiKeyService:
    def __init__(self, session: AsyncSession, settings: Settings):
        self._repo = ApiKeyRepository(session)
        self._audit = AuditService(session)
        self._settings = settings

    async def _issue(
        self, user_id: int, *, name: str, scopes: list[str], rate_limit: int,
        expires_at: datetime | None, rotated_from_id: int | None = None,
    ) -> tuple[ApiKey, str]:
        plaintext, prefix, digest = generate_api_key()
        key = await self._repo.add(
            ApiKey(
                user_id=user_id, name=name, key_prefix=prefix, key_hash=digest,
                scopes=scopes, rate_limit_per_minute=rate_limit, expires_at=expires_at,
                rotated_from_id=rotated_from_id,
            )
        )
        return key, plaintext

    async def create(
        self, user_id: int, payload: ApiKeyCreateRequest, request: Request | None = None
    ) -> tuple[ApiKey, str]:
        s = self._settings
        if await self._repo.count_active(user_id) >= s.api_key_max_active_per_user:
            raise ConflictError(
                f"At most {s.api_key_max_active_per_user} active API keys are allowed; revoke one first."
            )
        rate = payload.rate_limit_per_minute or s.api_key_default_rate_limit_per_minute
        rate = min(rate, s.api_key_max_rate_limit_per_minute)
        days = min(payload.expires_in_days or s.api_key_max_lifetime_days, s.api_key_max_lifetime_days)
        key, plaintext = await self._issue(
            user_id, name=payload.name, scopes=payload.scopes, rate_limit=rate,
            expires_at=datetime.now(timezone.utc) + timedelta(days=days),
        )
        await self._audit.record(
            "api_key.create", actor_user_id=user_id, resource_type="api_key", resource_id=key.id,
            details={"name": key.name, "scopes": key.scopes, "prefix": key.key_prefix}, request=request,
        )
        return key, plaintext

    async def rotate(
        self, user_id: int, key_id: int, grace_hours: int | None, request: Request | None = None
    ) -> tuple[ApiKey, str, ApiKey]:
        old = await self._repo.get(user_id, key_id)
        if old is None:
            raise NotFoundError("API key not found")
        now = datetime.now(timezone.utc)
        if key_status(old, now) != "active":
            raise ConflictError("Only an active key can be rotated")
        grace = self._settings.api_key_rotation_grace_hours if grace_hours is None else grace_hours
        # The successor keeps scopes and limit; its lifetime restarts.
        lifetime = self._settings.api_key_max_lifetime_days
        if old.expires_at is not None and old.created_at is not None:
            lifetime = max(1, min(lifetime, (old.expires_at - old.created_at).days or 1))
        new, plaintext = await self._issue(
            user_id, name=old.name, scopes=list(old.scopes or []),
            rate_limit=old.rate_limit_per_minute,
            expires_at=now + timedelta(days=lifetime), rotated_from_id=old.id,
        )
        if grace == 0:
            old.revoked_at = now
        else:
            end = now + timedelta(hours=grace)
            old.expires_at = end if old.expires_at is None else min(old.expires_at, end)
        await self._audit.record(
            "api_key.rotate", actor_user_id=user_id, resource_type="api_key", resource_id=old.id,
            details={"new_key_id": new.id, "grace_hours": grace}, request=request,
        )
        return new, plaintext, old

    async def revoke(self, user_id: int, key_id: int, request: Request | None = None) -> ApiKey:
        key = await self._repo.get(user_id, key_id)
        if key is None:
            raise NotFoundError("API key not found")
        if key.revoked_at is None:
            key.revoked_at = datetime.now(timezone.utc)
            await self._audit.record(
                "api_key.revoke", actor_user_id=user_id, resource_type="api_key",
                resource_id=key.id, request=request,
            )
        return key

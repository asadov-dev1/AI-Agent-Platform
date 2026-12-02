"""Runtime platform configuration owned by super administrators.

Durable truth: the ``platform_settings`` table. Every process keeps a
short in-process cache (``CACHE_TTL_SECONDS``) so the maintenance check
and feature gates do not query PostgreSQL on every request; a change
therefore takes effect on every API worker within that TTL, with no
service restart. The process that made the change drops its cache at
once.

Each key has a fixed, validated schema (``SettingsDocument``); unknown
keys are rejected, so this is not a generic key/value store.
"""
import time
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.domain.platform.models import PlatformSetting

logger = get_logger(__name__)

CACHE_TTL_SECONDS = 10.0

# Router-level gates in app/main.py. True = enabled (the default).
FEATURE_KEYS = ("marketplace", "browser_automation", "code_workspace", "research", "workflows", "public_demo")


class FeatureFlags(BaseModel):
    marketplace: bool = True
    browser_automation: bool = True
    code_workspace: bool = True
    research: bool = True
    workflows: bool = True
    public_demo: bool = True


class RegistrationPolicy(BaseModel):
    mode: Literal["open", "closed"] = "open"
    message: str = Field(default="", max_length=300)


class MaintenancePolicy(BaseModel):
    enabled: bool = False
    message: str = Field(default="", max_length=300)


class Announcement(BaseModel):
    enabled: bool = False
    level: Literal["info", "warning", "critical"] = "info"
    message: str = Field(default="", max_length=500)


class SettingsDocument(BaseModel):
    feature_flags: FeatureFlags = FeatureFlags()
    registration: RegistrationPolicy = RegistrationPolicy()
    maintenance: MaintenancePolicy = MaintenancePolicy()
    announcement: Announcement = Announcement()


SETTING_MODELS: dict[str, type[BaseModel]] = {
    "feature_flags": FeatureFlags,
    "registration": RegistrationPolicy,
    "maintenance": MaintenancePolicy,
    "announcement": Announcement,
}

_cache: tuple[float, SettingsDocument] | None = None


def invalidate_cache() -> None:
    global _cache
    _cache = None


async def _load(session: AsyncSession) -> SettingsDocument:
    rows = (await session.execute(select(PlatformSetting))).scalars().all()
    values = {}
    for row in rows:
        model = SETTING_MODELS.get(row.key)
        if model is None:
            continue
        try:
            values[row.key] = model.model_validate(row.value)
        except ValueError:
            # A malformed stored value falls back to the safe default and
            # is reported, rather than breaking every request.
            logger.error("platform_setting_invalid", extra={"key": row.key})
    return SettingsDocument(**values)


async def get_settings_document(session: AsyncSession | None = None) -> SettingsDocument:
    global _cache
    now = time.monotonic()
    if _cache is not None and now - _cache[0] < CACHE_TTL_SECONDS:
        return _cache[1]
    try:
        if session is not None:
            document = await _load(session)
        else:
            from app.database.session import get_session_factory

            async with get_session_factory()() as own:
                document = await _load(own)
    except Exception:
        # Keep serving defaults for one TTL instead of hammering an
        # unreachable database on every request; callers fail open.
        logger.warning("platform_settings_unavailable")
        _cache = (now, SettingsDocument())
        raise
    _cache = (now, document)
    return document


class PlatformSettingsService:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def current(self) -> SettingsDocument:
        return await _load(self._session)

    async def update(self, key: str, value: dict, actor_id: int) -> tuple[dict, dict]:
        """Validates and stores one setting; returns (before, after) for
        the audit record. The caller commits."""
        model = SETTING_MODELS.get(key)
        if model is None:
            from app.core.exceptions import NotFoundError

            raise NotFoundError("Unknown setting")
        try:
            after = model.model_validate(value).model_dump()
        except ValueError as exc:  # pydantic ValidationError; messages only, no input echo
            from app.core.exceptions import ValidationAppError

            fields = ", ".join(".".join(str(p) for p in e["loc"]) for e in exc.errors())  # type: ignore[attr-defined]
            raise ValidationAppError(f"Invalid value for {key}: {fields}") from None
        before = getattr(await self.current(), key).model_dump()
        await self._session.execute(
            insert(PlatformSetting)
            .values(key=key, value=after, updated_by=actor_id)
            .on_conflict_do_update(
                index_elements=[PlatformSetting.key],
                set_={"value": after, "updated_by": actor_id, "updated_at": func.now()},
            )
        )
        invalidate_cache()
        return before, after

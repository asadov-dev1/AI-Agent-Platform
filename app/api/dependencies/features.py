"""Router-level feature gates driven by the super-admin ``feature_flags``
setting. Attached in app/main.py with ``include_router(...,
dependencies=[Depends(feature_gate("..."))])``, so a disabled feature is
refused on the server, not merely hidden in the UI."""
from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import FeatureDisabledError
from app.database.session import get_db_session
from app.core.logging import get_logger

logger = get_logger(__name__)


def feature_gate(feature: str):
    from app.services.platform_settings_service import FEATURE_KEYS

    if feature not in FEATURE_KEYS:
        raise ValueError(f"unknown feature flag: {feature}")

    async def dependency(session: AsyncSession = Depends(get_db_session)) -> None:
        from app.services.platform_settings_service import get_settings_document

        try:
            flags = (await get_settings_document(session)).feature_flags
        except Exception:  # noqa: BLE001 - unreadable settings keep defaults (enabled)
            logger.warning("feature_gate_settings_unavailable", extra={"feature": feature})
            return
        if not getattr(flags, feature):
            raise FeatureDisabledError("This feature is currently disabled by the platform operator")

    return dependency

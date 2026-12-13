"""Runtime registry of AI providers added in the Super Admin panel.

Durable truth: the ``llm_providers`` table. Each process keeps an
in-process snapshot of the ENABLED providers, refreshed together with the
platform settings (same 10 s TTL: API processes on every request via the
maintenance middleware, workers before each execution). Keys are held
decrypted only in this snapshot, in memory, and never logged or returned.

Model ids: ``p/<slug>/<provider model id>``.
"""
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger

logger = get_logger(__name__)

PREFIX = "p/"
KEY_PURPOSE = "llm-provider-key"


@dataclass(frozen=True)
class RuntimeProvider:
    slug: str
    display_name: str
    endpoint: str
    api_key: str
    models: tuple[str, ...]


_snapshot: dict[str, RuntimeProvider] = {}


def model_id(slug: str, model: str) -> str:
    return f"{PREFIX}{slug}/{model}"


def split_model(model: str) -> tuple[str, str] | None:
    """('slug', 'provider model') for a ``p/`` id, else None."""
    if not model.startswith(PREFIX):
        return None
    slug, _, inner = model[len(PREFIX):].partition("/")
    return (slug, inner) if slug and inner else None


def get(slug: str) -> RuntimeProvider | None:
    return _snapshot.get(slug)


def all_model_ids() -> set[str]:
    return {model_id(p.slug, m) for p in _snapshot.values() for m in p.models}


def providers() -> list[RuntimeProvider]:
    return sorted(_snapshot.values(), key=lambda p: p.slug)


async def reload(session: AsyncSession) -> None:
    global _snapshot
    from app.core.config import get_settings
    from app.domain.providers.models import LlmProvider
    from app.marketplace.secret_box import SecretBoxError, unseal

    settings = get_settings()
    rows = (await session.execute(select(LlmProvider).where(LlmProvider.enabled.is_(True)))).scalars().all()
    fresh: dict[str, RuntimeProvider] = {}
    for row in rows:
        try:
            key = unseal(settings, row.api_key_sealed, KEY_PURPOSE)["api_key"]
        except (SecretBoxError, KeyError, TypeError):
            logger.error("llm_provider_key_unreadable", extra={"provider": row.slug})
            continue
        fresh[row.slug] = RuntimeProvider(
            row.slug, row.display_name, row.endpoint, key, tuple(m for m in row.models if isinstance(m, str))
        )
    _snapshot = fresh


def reset() -> None:
    """Tests only."""
    global _snapshot
    _snapshot = {}

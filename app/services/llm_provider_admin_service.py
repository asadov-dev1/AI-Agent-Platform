"""Super-admin management of AI providers (no env or code change).

Any OpenAI-compatible chat-completions API can be added: the endpoint must
be https and resolve only to public addresses (no internal network, no
cloud metadata). The key is encrypted at rest and never returned. After a
change the in-process registry is refreshed at once in this process and
within ~10 s everywhere else. New models are added to the platform catalog
automatically; a stored model policy (allow-list) still applies.

Known limit: the public-address check runs when the provider is saved and
tested; a DNS record changed afterwards is not re-checked on every call.
"""
from __future__ import annotations

import time
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.providers.models import LlmProvider
from app.marketplace.secret_box import hint, seal, unseal
from app.services import provider_registry
from app.services.platform_settings_service import invalidate_cache

RESERVED_SLUGS = {"openrouter", "groq"}
MAX_MODELS = 200
_TEST_TIMEOUT = 15.0


def view(row: LlmProvider) -> dict:
    return {
        "id": row.id, "slug": row.slug, "display_name": row.display_name, "endpoint": row.endpoint,
        "api_key_hint": row.api_key_hint, "models": list(row.models), "enabled": row.enabled,
        "model_ids": [provider_registry.model_id(row.slug, m) for m in row.models],
        "created_at": row.created_at, "updated_at": row.updated_at,
    }


def normalise_endpoint(raw: str) -> str:
    url = raw.strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValidationAppError("The endpoint must be an https URL without credentials")
    if parts.port not in (None, 443):
        raise ValidationAppError("Only the default https port is allowed")
    if parts.query or parts.fragment:
        raise ValidationAppError("The endpoint must not contain a query or fragment")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"
    return url


async def _check_public(endpoint: str) -> None:
    from app.tools.base import ToolExecutionError
    from app.tools.http_fetch_tool import resolve_public_address

    try:
        await resolve_public_address(urlsplit(endpoint).hostname or "")
    except ToolExecutionError as exc:
        raise ValidationAppError(f"Endpoint rejected: {exc}") from None


def _clean_models(models: list[str]) -> list[str]:
    cleaned = []
    for m in models:
        m = m.strip()
        if not m or len(m) > 120 or any(c.isspace() for c in m):
            raise ValidationAppError(f"Invalid model id: {m[:40]!r}")
        if m not in cleaned:
            cleaned.append(m)
    if len(cleaned) > MAX_MODELS:
        raise ValidationAppError(f"At most {MAX_MODELS} models per provider")
    return cleaned


class LlmProviderAdminService:
    def __init__(self, session: AsyncSession, settings: Settings):
        self._session = session
        self._settings = settings

    async def _refresh(self) -> None:
        await self._session.flush()
        invalidate_cache()
        await provider_registry.reload(self._session)

    async def list(self) -> list[dict]:
        rows = (await self._session.execute(select(LlmProvider).order_by(LlmProvider.slug))).scalars()
        return [view(r) for r in rows]

    async def get(self, provider_id: int) -> LlmProvider:
        row = await self._session.get(LlmProvider, provider_id)
        if row is None:
            raise NotFoundError("Provider not found")
        return row

    async def create(self, slug: str, display_name: str, endpoint: str, api_key: str, models: list[str], actor: int) -> LlmProvider:
        if slug in RESERVED_SLUGS:
            raise ValidationAppError("That id is reserved for a built-in provider")
        if (await self._session.execute(select(LlmProvider.id).where(LlmProvider.slug == slug))).first():
            raise ConflictError("A provider with this id already exists")
        endpoint = normalise_endpoint(endpoint)
        await _check_public(endpoint)
        row = LlmProvider(
            slug=slug, display_name=display_name.strip(), endpoint=endpoint,
            api_key_sealed=seal(self._settings, {"api_key": api_key}, provider_registry.KEY_PURPOSE),
            api_key_hint=hint(api_key), models=_clean_models(models), enabled=True, updated_by=actor,
        )
        self._session.add(row)
        await self._refresh()
        return row

    async def update(self, provider_id: int, *, display_name: str | None, endpoint: str | None,
                     api_key: str | None, models: list[str] | None, enabled: bool | None, actor: int) -> tuple[LlmProvider, list[str]]:
        row = await self.get(provider_id)
        changed = []
        if display_name is not None:
            row.display_name = display_name.strip(); changed.append("display_name")
        if endpoint is not None:
            normalised = normalise_endpoint(endpoint)
            await _check_public(normalised)
            row.endpoint = normalised; changed.append("endpoint")
        if api_key:
            row.api_key_sealed = seal(self._settings, {"api_key": api_key}, provider_registry.KEY_PURPOSE)
            row.api_key_hint = hint(api_key); changed.append("api_key")
        if models is not None:
            row.models = _clean_models(models); changed.append("models")
        if enabled is not None:
            row.enabled = enabled; changed.append("enabled")
        row.updated_by = actor
        await self._refresh()
        return row, changed

    async def delete(self, provider_id: int) -> LlmProvider:
        row = await self.get(provider_id)
        await self._session.delete(row)
        await self._refresh()
        return row

    async def test(self, provider_id: int, discover: bool) -> dict:
        """Calls the provider's ``/models`` listing (no tokens spent).
        With ``discover`` the returned ids are offered for import."""
        row = await self.get(provider_id)
        await _check_public(row.endpoint)
        key = unseal(self._settings, row.api_key_sealed, provider_registry.KEY_PURPOSE)["api_key"]
        models_url = row.endpoint[: -len("/chat/completions")] + "/models"
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=_TEST_TIMEOUT, follow_redirects=False) as client:
                resp = await client.get(models_url, headers={"Authorization": f"Bearer {key}"})
        except httpx.HTTPError as exc:
            return {"ok": False, "status": None, "error": type(exc).__name__, "latency_ms": None, "models": []}
        latency = int((time.perf_counter() - started) * 1000)
        found: list[str] = []
        if resp.status_code == 200 and discover:
            try:
                data = resp.json().get("data", [])
                found = sorted({d["id"] for d in data if isinstance(d, dict) and isinstance(d.get("id"), str)})[:MAX_MODELS]
            except (ValueError, AttributeError):
                found = []
        return {
            "ok": resp.status_code == 200, "status": resp.status_code, "latency_ms": latency,
            "error": None if resp.status_code == 200 else f"HTTP {resp.status_code}", "models": found,
        }

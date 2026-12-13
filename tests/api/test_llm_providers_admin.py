"""AI providers added from the Super Admin panel: encrypted key never
returned, SSRF-safe endpoint, live in the catalog and routing, audited."""
import pytest
from sqlalchemy import select

from app.agents.model_router import ModelRouter
from app.clients.llm.openrouter_client import OpenRouterClient
from app.core.config import get_settings
from app.domain.audit.models import AuditLog
from app.domain.providers.models import LlmProvider
from app.services import provider_registry
from tests.api.test_super_admin import _superadmin
from tests.org_helpers import relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import register_and_login

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")
SA = "/api/v1/super-admin/providers"
KEY = "sk-test-secret-value-1234"


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    import app.tools.http_fetch_tool as fetch

    async def fake(host):
        if host.endswith(".internal"):
            from app.tools.base import ToolExecutionError
            raise ToolExecutionError("That host is not a public internet address.")
        return "93.184.216.34"

    monkeypatch.setattr(fetch, "resolve_public_address", fake)
    provider_registry.reset()
    yield
    provider_registry.reset()


async def test_provider_lifecycle(client, db_session):
    headers, _ = await _superadmin(client, db_session)
    created = await client.post(SA, headers=headers, json={
        "slug": "acme", "display_name": "Acme AI", "endpoint": "https://api.acme.example/v1",
        "api_key": KEY, "models": ["acme-large", "acme-small", "acme-large"]})
    assert created.status_code == 201, created.text
    body = created.json()
    assert KEY not in created.text and body["api_key_hint"] == "…1234"
    assert body["endpoint"] == "https://api.acme.example/v1/chat/completions"
    assert body["models"] == ["acme-large", "acme-small"]

    row = (await db_session.execute(select(LlmProvider))).scalar_one()
    assert KEY not in row.api_key_sealed

    # Live in this process: catalog and routing, no env change.
    assert "p/acme/acme-large" in ModelRouter(get_settings()).catalog().__repr__()
    provider, url, key, payload = OpenRouterClient(get_settings())._route({"model": "p/acme/acme-small"})
    assert (provider, url, key, payload["model"]) == ("p:acme", body["endpoint"], KEY, "acme-small")

    listed = await client.get(SA, headers=headers)
    assert KEY not in listed.text

    off = await client.patch(f"{SA}/{body['id']}", headers=headers, json={"enabled": False})
    assert off.json()["enabled"] is False
    assert not ModelRouter(get_settings()).is_allowed_model("p/acme/acme-large")

    audit = (await db_session.execute(select(AuditLog).where(AuditLog.action.like("superadmin.provider.%")))).scalars().all()
    assert {a.action for a in audit} == {"superadmin.provider.create", "superadmin.provider.update"}
    assert all(KEY not in str(a.details) for a in audit)
    assert (await client.delete(f"{SA}/{body['id']}", headers=headers)).status_code == 204


async def test_provider_validation_and_access(client, db_session):
    headers, _ = await _superadmin(client, db_session)
    base = {"display_name": "X", "api_key": KEY, "models": ["m"]}
    for slug, endpoint in [("bad1", "http://api.example.com/v1"), ("bad2", "https://meta.internal/v1"),
                           ("groq", "https://api.example.com/v1"), ("bad3", "https://u:p@api.example.com/v1")]:
        r = await client.post(SA, headers=headers, json={**base, "slug": slug, "endpoint": endpoint})
        assert r.status_code == 422, (slug, r.text)
    user = await register_and_login(client, "plain_provider_user")
    assert (await client.get(SA, headers=user)).status_code == 403

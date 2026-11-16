"""Usage quotas: limits, the pre-work gate, and admin overrides."""
from decimal import Decimal

from app.core.config import get_settings
from app.repositories.usage_repository import UsageRepository
from tests.platform_helpers import fake_analyzer, make_admin, register_and_login, user_id_of


async def _conversation(client, headers) -> int:
    response = await client.post("/api/v1/conversations", json={}, headers=headers)
    assert response.status_code in (200, 201), response.text
    return response.json()["id"]


async def test_default_quota_is_unlimited(client):
    headers = await register_and_login(client, "quota_default")
    quota = (await client.get("/api/v1/usage/quota", headers=headers)).json()
    assert quota["monthly_token_limit"] == 0
    assert quota["daily_message_limit"] == 0
    assert quota["exceeded"] is None and quota["has_override"] is False


async def test_daily_message_limit_blocks_before_any_provider_call(client, db_session, monkeypatch):
    admin_headers = await register_and_login(client, "quota_admin")
    await make_admin(db_session, await user_id_of(client, admin_headers))
    headers = await register_and_login(client, "quota_user")
    uid = await user_id_of(client, headers)

    put = await client.put(
        f"/api/v1/admin/users/{uid}/quota",
        json={"daily_message_limit": 1},
        headers=admin_headers,
    )
    assert put.status_code == 200 and put.json()["daily_message_limit"] == 1

    analyzer_calls = fake_analyzer(monkeypatch)
    conversation_id = await _conversation(client, headers)
    first = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "hello"},
        headers=headers,
    )
    assert first.status_code == 202
    assert analyzer_calls["count"] == 1

    second = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "again"},
        headers=headers,
    )
    assert second.status_code == 429
    assert second.json()["error"] == "quota_exceeded"
    # The gate runs before the Task Analyzer: no provider spend, and
    # nothing was written for the rejected message.
    assert analyzer_calls["count"] == 1
    messages = await client.get(
        f"/api/v1/conversations/{conversation_id}/messages", headers=headers
    )
    assert [m["content"] for m in messages.json() if m["role"] == "user"] == ["hello"]

    quota = (await client.get("/api/v1/usage/quota", headers=headers)).json()
    assert quota["exceeded"] == "daily_messages" and quota["daily_messages_used"] == 1


async def test_monthly_token_and_cost_limits(client, db_session, monkeypatch):
    headers = await register_and_login(client, "quota_tokens")
    uid = await user_id_of(client, headers)
    await UsageRepository(db_session).add(
        user_id=uid, conversation_id=None, message_id=None, model_id="m", agent_id=None,
        input_tokens=600, output_tokens=400, total_tokens=1000, cost_usd="0.250000",
    )
    await db_session.commit()

    settings = get_settings()
    monkeypatch.setattr(settings, "quota_default_monthly_tokens", 1000)
    quota = (await client.get("/api/v1/usage/quota", headers=headers)).json()
    assert quota["monthly_tokens_used"] == 1000 and quota["exceeded"] == "monthly_tokens"

    monkeypatch.setattr(settings, "quota_default_monthly_tokens", 0)
    monkeypatch.setattr(settings, "quota_default_monthly_cost_usd", Decimal("0.25"))
    quota = (await client.get("/api/v1/usage/quota", headers=headers)).json()
    assert quota["monthly_cost_used_usd"] == "0.250000" and quota["exceeded"] == "monthly_cost"

    monkeypatch.setattr(settings, "quota_default_monthly_cost_usd", Decimal("0.26"))
    quota = (await client.get("/api/v1/usage/quota", headers=headers)).json()
    assert quota["exceeded"] is None


async def test_override_zero_means_unlimited_and_null_restores_default(
    client, db_session, monkeypatch
):
    admin_headers = await register_and_login(client, "quota_admin3")
    admin_id = await user_id_of(client, admin_headers)
    await make_admin(db_session, admin_id)
    monkeypatch.setattr(get_settings(), "quota_default_daily_messages", 5)

    status = (await client.get("/api/v1/usage/quota", headers=admin_headers)).json()
    assert status["daily_message_limit"] == 5

    url = f"/api/v1/admin/users/{admin_id}/quota"
    unlimited = await client.put(url, json={"daily_message_limit": 0}, headers=admin_headers)
    assert unlimited.json()["daily_message_limit"] == 0 and unlimited.json()["has_override"]

    cleared = await client.put(url, json={}, headers=admin_headers)
    assert cleared.json()["daily_message_limit"] == 5 and not cleared.json()["has_override"]

    assert (
        await client.put(url, json={"daily_message_limit": -1}, headers=admin_headers)
    ).status_code == 422


async def test_regular_user_cannot_change_quotas(client):
    headers = await register_and_login(client, "quota_selfserve")
    uid = await user_id_of(client, headers)
    response = await client.put(
        f"/api/v1/admin/users/{uid}/quota", json={"daily_message_limit": 0}, headers=headers
    )
    assert response.status_code == 403

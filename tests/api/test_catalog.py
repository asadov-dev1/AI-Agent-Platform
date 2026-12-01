import json
import pytest
from app.clients.llm.base import LLMUsage

pytestmark = pytest.mark.asyncio


async def test_catalog_models_requires_authentication(client):
    """Unauthenticated requests to the model catalog are rejected."""
    resp = await client.get("/api/v1/models")
    assert resp.status_code in (401, 403)


async def test_catalog_agents_requires_authentication(client):
    """Unauthenticated requests to the agent catalog are rejected."""
    resp = await client.get("/api/v1/agents")
    assert resp.status_code in (401, 403)


async def test_catalog_models_returns_safe_fields_only(client):
    """Authenticated model catalog returns only approved public fields."""
    # Register and login
    reg = await client.post(
        "/api/v1/auth/register",
        json={"username": "catalog_user_models", "password": "hunter22222"},
    )
    assert reg.status_code == 201

    login = await client.post(
        "/api/v1/auth/login",
        json={"username": "catalog_user_models", "password": "hunter22222"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    resp = await client.get("/api/v1/models", headers=headers)
    assert resp.status_code == 200

    models = resp.json()
    assert isinstance(models, list)

    # Each model entry must contain only the allowed fields
    for model in models:
        # The catalog now also carries what a user needs to choose a
        # model: the routing tier(s) it serves, its per-token price and
        # its fallback chain. Still an explicit, closed field list.
        assert set(model.keys()) == {
            "model_id",
            "display_name",
            "provider",
            "tiers",
            "is_default",
            "input_per_token_usd",
            "output_per_token_usd",
            "fallbacks",
        }
        assert isinstance(model["model_id"], str)
        assert isinstance(model["display_name"], str)

    # Verify internal fields are NOT exposed
    for model in models:
        # Only the provider NAME is exposed (no URL, key or routing internals).
        assert model["provider"] in {"openrouter", "groq"}
        assert "tier" not in model
        assert "capabilities" not in model
        assert "context_window" not in model
        assert "available" not in model
        assert "pricing" not in model


async def test_catalog_agents_returns_safe_fields_only(client):
    """Authenticated agent catalog returns only approved public fields."""
    reg = await client.post(
        "/api/v1/auth/register",
        json={"username": "catalog_user_agents", "password": "hunter22222"},
    )
    assert reg.status_code == 201

    login = await client.post(
        "/api/v1/auth/login",
        json={"username": "catalog_user_agents", "password": "hunter22222"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    resp = await client.get("/api/v1/agents", headers=headers)
    assert resp.status_code == 200

    agents = resp.json()
    assert isinstance(agents, list)

    # Each agent entry must contain only the allowed fields
    for agent in agents:
        assert set(agent.keys()) == {
            "agent_id", "display_name", "description", "capabilities", "source",
        }
        assert isinstance(agent["agent_id"], str)
        assert isinstance(agent["display_name"], str)
        assert isinstance(agent["description"], str)
        assert isinstance(agent["capabilities"], list)

    # Verify internal fields are NOT exposed
    for agent in agents:
        assert "system_prompt" not in agent
        assert "allowed_tool_ids" not in agent
        assert "allowed_tools" not in agent
        assert "internal_id" not in agent
        assert "permissions" not in agent


async def test_catalog_models_rejects_invalid_model_override(client):
    """Invalid model override is rejected with 422."""
    reg = await client.post(
        "/api/v1/auth/register",
        json={"username": "catalog_user_invalid_model", "password": "hunter22222"},
    )
    assert reg.status_code == 201

    login = await client.post(
        "/api/v1/auth/login",
        json={"username": "catalog_user_invalid_model", "password": "hunter22222"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Create a conversation first
    conv = await client.post("/api/v1/conversations", json={"title": "test"}, headers={"Authorization": f"Bearer {login.json()['access_token']}"})
    assert conv.status_code == 201
    conv_id = conv.json()["id"]

    # Try to send a message with an invalid model
    resp = await client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "test", "preferred_model": "invalid/nonexistent-model"},
        headers={"Authorization": f"Bearer {login.json()['access_token']}"},
    )
    assert resp.status_code == 422
    assert "Model not permitted" in resp.json().get("detail", "") or "Model not permitted" in str(resp.json())


async def test_catalog_agents_rejects_invalid_agent_override(client):
    """Invalid agent override is rejected with 422."""
    reg = await client.post(
        "/api/v1/auth/register",
        json={"username": "catalog_user_invalid_agent", "password": "hunter22222"},
    )
    assert reg.status_code == 201

    login = await client.post(
        "/api/v1/auth/login",
        json={"username": "catalog_user_invalid_agent", "password": "hunter22222"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    conv = await client.post("/api/v1/conversations", json={"title": "test"}, headers=headers)
    assert conv.status_code == 201
    conv_id = conv.json()["id"]

    resp = await client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "test", "preferred_agent_id": "totally_made_up_agent"},
        headers=headers,
    )
    assert resp.status_code == 422
    assert "Unknown agent id" in resp.json().get("detail", "") or "Unknown agent id" in str(resp.json())


async def test_catalog_models_auto_selection_works(client, monkeypatch):
    """When no model override is provided, auto-selection works and returns a valid model."""
    # Mock the Task Analyzer's LLM client to avoid external API calls
    class FakeAnalyzerLLMClient:
        def __init__(self, *args, **kwargs):
            pass

        async def complete(self, messages, temperature=None, model=None, max_tokens=None):
            return json.dumps({
                "task_category": "general",
                "complexity": "low",
                "required_agents": [],
                "required_tools": [],
                "estimated_risk_level": "low",
                "suggested_execution_steps": [],
            }), LLMUsage()

    import app.services.chat_factory as chat_route
    monkeypatch.setattr(chat_route, "OpenRouterClient", FakeAnalyzerLLMClient)
    monkeypatch.setattr(
        chat_route.CeleryTaskQueue,
        "enqueue_chat_task",
        lambda self, message_id, request_id=None: None,
    )

    reg = await client.post(
        "/api/v1/auth/register",
        json={"username": "catalog_user_auto_model", "password": "hunter22222"},
    )
    assert reg.status_code == 201

    login = await client.post(
        "/api/v1/auth/login",
        json={"username": "catalog_user_auto_model", "password": "hunter22222"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    conv = await client.post("/api/v1/conversations", json={"title": "test"}, headers=headers)
    assert conv.status_code == 201
    conv_id = conv.json()["id"]

    # Send message without model override
    resp = await client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "hello world"},
        headers=headers,
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "pending"
    assert body["selected_model"] is not None
    assert isinstance(body["selected_model"], str)


async def test_catalog_agents_auto_selection_works(client, monkeypatch):
    """When no agent override is provided, auto-selection works and returns a valid agent."""
    # Mock the Task Analyzer's LLM client to avoid external API calls
    class FakeAnalyzerLLMClient:
        def __init__(self, *args, **kwargs):
            pass

        async def complete(self, messages, temperature=None, model=None, max_tokens=None):
            return json.dumps({
                "task_category": "general",
                "complexity": "low",
                "required_agents": [],
                "required_tools": [],
                "estimated_risk_level": "low",
                "suggested_execution_steps": [],
            }), LLMUsage()

    import app.services.chat_factory as chat_route
    monkeypatch.setattr(chat_route, "OpenRouterClient", FakeAnalyzerLLMClient)
    monkeypatch.setattr(
        chat_route.CeleryTaskQueue,
        "enqueue_chat_task",
        lambda self, message_id, request_id=None: None,
    )

    reg = await client.post(
        "/api/v1/auth/register",
        json={"username": "catalog_user_auto_agent", "password": "hunter22222"},
    )
    assert reg.status_code == 201

    login = await client.post(
        "/api/v1/auth/login",
        json={"username": "catalog_user_auto_agent", "password": "hunter22222"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    conv = await client.post("/api/v1/conversations", json={"title": "test"}, headers=headers)
    assert conv.status_code == 201
    conv_id = conv.json()["id"]

    resp = await client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "hello world"},
        headers=headers,
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "pending"
    assert body["selected_agent_id"] is not None
    assert isinstance(body["selected_agent_id"], str)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
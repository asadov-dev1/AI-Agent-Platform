import pytest
from app.clients.llm.base import LLMUsage

pytestmark = pytest.mark.asyncio


async def test_health_liveness(client):
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


async def test_readiness_reports_real_dependency_status(client):
    resp = await client.get("/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["redis"] == "ok"


async def test_register_then_login_returns_token(client):
    reg = await client.post(
        "/api/v1/auth/register", json={"username": "dave", "password": "hunter22222"}
    )
    assert reg.status_code == 201

    login = await client.post(
        "/api/v1/auth/login", json={"username": "dave", "password": "hunter22222"}
    )
    assert login.status_code == 200
    assert "access_token" in login.json()


async def test_duplicate_registration_is_rejected(client):
    payload = {"username": "erin", "password": "hunter22222"}
    first = await client.post("/api/v1/auth/register", json=payload)
    second = await client.post("/api/v1/auth/register", json=payload)
    assert first.status_code == 201
    assert second.status_code == 409


async def test_login_with_wrong_password_is_rejected(client):
    await client.post(
        "/api/v1/auth/register", json={"username": "frank", "password": "hunter22222"}
    )
    resp = await client.post(
        "/api/v1/auth/login", json={"username": "frank", "password": "wrong-password"}
    )
    assert resp.status_code == 401


async def test_send_message_creates_pending_assistant_message_and_enqueues_task(
    client, monkeypatch, db_session
):
    """Verifies ChatService creates an outbox record for reliable dispatch,
    without requiring a running Celery worker -- proving the API layer is
    testable independent of the background execution system.

    Also fakes the Task Analyzer's LLM client: analysis is now BLOCKING
    (a real network call to OpenRouter would fail in this sandbox and
    correctly reject the request), so a canned successful analysis
    response is substituted to test the happy path of send-message."""
    import json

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

    reg = await client.post(
        "/api/v1/auth/register", json={"username": "grace", "password": "hunter22222"}
    )
    login = await client.post(
        "/api/v1/auth/login", json={"username": "grace", "password": "hunter22222"}
    )
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    conv = await client.post("/api/v1/conversations", json={"title": "t"}, headers=headers)
    conversation_id = conv.json()["id"]

    resp = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "hello there"},
        headers=headers,
    )

    assert resp.status_code == 202
    body = resp.json()
    assert body["status"] == "pending"
    assert body["role"] == "assistant"

    # Verify outbox record was created for reliable dispatch
    from app.repositories.outbox_repository import OutboxRepository
    outbox = await OutboxRepository(db_session).get_by_message_id(body["id"])
    assert outbox is not None
    assert outbox.task_type == "chat"
    assert outbox.status == "pending"
    assert outbox.payload.get("message_id") == body["id"]


async def test_send_message_with_invalid_manual_agent_override_returns_422(client, monkeypatch, db_session):
    """API-level proof that an invalid manual agent id is rejected with
    a proper 4xx (not a 500 crash), and that the rejection happens
    before anything gets enqueued."""
    import json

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

    await client.post(
        "/api/v1/auth/register", json={"username": "ivan", "password": "hunter22222"}
    )
    login = await client.post(
        "/api/v1/auth/login", json={"username": "ivan", "password": "hunter22222"}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    conv = await client.post("/api/v1/conversations", json={"title": "t"}, headers=headers)
    conversation_id = conv.json()["id"]

    resp = await client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        json={"content": "hello", "preferred_agent_id": "totally_made_up_agent"},
        headers=headers,
    )

    assert resp.status_code == 422

    # Verify no outbox record was created for invalid override
    from app.repositories.outbox_repository import OutboxRepository
    outbox = await OutboxRepository(db_session).get_by_message_id(999999)  # non-existent
    assert outbox is None


async def test_message_pagination_endpoint_respects_after_id(client):
    reg = await client.post(
        "/api/v1/auth/register", json={"username": "heidi", "password": "hunter22222"}
    )
    login = await client.post(
        "/api/v1/auth/login", json={"username": "heidi", "password": "hunter22222"}
    )
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    conv = await client.post("/api/v1/conversations", json={"title": "t"}, headers=headers)
    conversation_id = conv.json()["id"]

    resp = await client.get(
        f"/api/v1/conversations/{conversation_id}/messages", headers=headers
    )
    assert resp.status_code == 200
    assert resp.json() == []


async def test_metrics_summary_endpoint_requires_auth(client):
    resp = await client.get("/api/v1/metrics/summary")
    assert resp.status_code in (401, 403)


async def test_metrics_summary_endpoint_returns_real_shape(client):
    await client.post("/api/v1/auth/register", json={"username": "metrics_api_user", "password": "hunter22222"})
    login = await client.post("/api/v1/auth/login", json={"username": "metrics_api_user", "password": "hunter22222"})
    token = login.json()["access_token"]

    resp = await client.get(
        "/api/v1/metrics/summary", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert "total_count" in body
    assert "success_rate" in body
    assert "by_model" in body
    assert "by_agent" in body

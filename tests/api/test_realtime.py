import asyncio
import json

import pytest
from app.clients.llm.base import LLMUsage

pytestmark = pytest.mark.asyncio


async def _register_and_login(client, username: str) -> str:
    await client.post("/api/v1/auth/register", json={"username": username, "password": "hunter22222"})
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": "hunter22222"})
    return resp.json()["access_token"]


async def test_cannot_stream_another_users_conversation(independent_session_client):
    client = independent_session_client
    token_a = await _register_and_login(client, "sse_user_a")
    token_b = await _register_and_login(client, "sse_user_b")

    conv = await client.post(
        "/api/v1/conversations",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"title": "private"},
    )
    conv_id = conv.json()["id"]

    resp = await client.get(
        f"/api/v1/conversations/{conv_id}/messages/stream",
        headers={"Authorization": f"Bearer {token_b}"},
    )
    assert resp.status_code == 404


async def test_stream_requires_authentication(independent_session_client):
    client = independent_session_client
    conv_id = 999999
    resp = await client.get(f"/api/v1/conversations/{conv_id}/messages/stream")
    assert resp.status_code in (401, 403)


async def test_stream_emits_event_when_message_status_changes(independent_session_client, monkeypatch):
    """Exercises the SSE route's actual polling/diff/emit logic directly
    against real PostgreSQL, without going through httpx's ASGITransport
    HTTP streaming path.

    Why not drive this through client.stream(): a live, real-infrastructure
    reproduction (real Postgres, a real uvicorn process, a real `curl -N`
    client, and a separate process committing the status change) proved
    the production route works correctly end to end. A follow-up
    diagnostic isolated the failure to httpx.ASGITransport's handling of
    a long-lived sse-starlette EventSourceResponse specifically: the
    stream never delivered a single byte within the harness, even though
    an independently-run flipper task demonstrably executed and committed
    the change. That is a test-harness limitation, not a defect in
    app/api/routes/realtime.py -- so this test calls the route function
    directly and iterates its real EventSourceResponse.body_iterator,
    which is the actual async generator the production ASGI stack drives
    in exactly the same way -- only the HTTP transport layer is bypassed.
    """
    client = independent_session_client
    import json
    from unittest.mock import AsyncMock

    from app.api.routes.realtime import stream_messages
    from app.core.security import decode_access_token
    from app.core.config import get_settings
    from app.repositories.user_repository import UserRepository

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

    token = await _register_and_login(client, "sse_user_d")
    conv = await client.post(
        "/api/v1/conversations",
        headers={"Authorization": f"Bearer {token}"},
        json={"title": "chat"},
    )
    conv_id = conv.json()["id"]

    send = await client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        headers={"Authorization": f"Bearer {token}"},
        json={"content": "hello"},
    )
    assert send.status_code == 202
    pending_id = send.json()["id"]

    # Resolve the same User object get_current_user would have produced,
    # using the same real DB session the test's HTTP calls used.
    from app.database.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        user_id = decode_access_token(token, get_settings()).user_id
        current_user = await UserRepository(session).get_by_id(user_id)

    fake_request = AsyncMock()
    fake_request.is_disconnected = AsyncMock(return_value=False)

    async def flip_to_completed_after_delay():
        await asyncio.sleep(0.6)
        async with factory() as flip_session:
            from app.repositories.message_repository import MessageRepository

            ok = await MessageRepository(flip_session).complete_pending(
                pending_id, "hi there!"
            )
            await flip_session.commit()
            assert ok is True

    flipper = asyncio.create_task(flip_to_completed_after_delay())

    response = await stream_messages(conv_id, fake_request, current_user)

    events = []
    async with asyncio.timeout(10):
        async for chunk in response.body_iterator:
            data = json.loads(chunk["data"])
            events.append(data)
            if data.get("id") == pending_id and data.get("status") == "completed":
                break

    await flipper

    completed_events = [
        e for e in events if e.get("id") == pending_id and e.get("status") == "completed"
    ]
    assert len(completed_events) == 1
    assert completed_events[0]["content"] == "hi there!"

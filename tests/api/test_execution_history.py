"""GET /api/v1/executions...: execution history, ordered events, and the
ownership boundary around them."""
import json

import pytest
from sqlalchemy import text

from app.clients.llm.base import LLMUsage
from app.core.event_payload_sanitizer import REDACTED
from app.core.security import decode_access_token
from app.core.config import get_settings
from app.database.session import get_session_factory
from app.repositories.user_repository import UserRepository
from tests.execution_fixtures import (
    append_event,
    create_conversation,
    create_pending_execution,
    finish_execution,
)

pytestmark = pytest.mark.asyncio


async def _login(client, username: str) -> dict:
    await client.post(
        "/api/v1/auth/register", json={"username": username, "password": "hunter22222"}
    )
    resp = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": "hunter22222"}
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _user(session, headers: dict):
    token = headers["Authorization"].split()[1]
    user_id = decode_access_token(token, get_settings()).user_id
    return await UserRepository(session).get_by_id(user_id)


class _Scenario:
    """Two users; alice has two conversations with executions, bob one."""

    async def build(self, client):
        self.alice = await _login(client, "history_alice")
        self.bob = await _login(client, "history_bob")
        factory = get_session_factory()
        async with factory() as session:
            alice = await _user(session, self.alice)
            bob = await _user(session, self.bob)
            self.alice_conv = await create_conversation(session, alice)
            self.alice_conv_2 = await create_conversation(session, alice)
            self.bob_conv = await create_conversation(session, bob)
            self.a1 = await create_pending_execution(session, alice, self.alice_conv)
            self.a2 = await create_pending_execution(session, alice, self.alice_conv)
            self.a3 = await create_pending_execution(session, alice, self.alice_conv_2)
            self.b1 = await create_pending_execution(session, bob, self.bob_conv)
            await append_event(session, self.a1, "execution_started", {"agent_id": "general_agent"})
            await append_event(session, self.a1, "tool_started", {"tool_id": "calculator", "call_index": 1})
            await append_event(session, self.a1, "tool_completed", {"tool_id": "calculator", "call_index": 1, "result": "42"})
            await finish_execution(session, self.a1, "the answer")
        return self


@pytest.fixture
async def scenario(independent_session_client):
    return await _Scenario().build(independent_session_client)


async def test_history_endpoints_require_authentication(independent_session_client):
    client = independent_session_client
    for path in ("/api/v1/executions", "/api/v1/executions/1", "/api/v1/executions/1/events"):
        assert (await client.get(path)).status_code in (401, 403)


async def test_list_returns_only_the_callers_executions_newest_first(
    independent_session_client, scenario
):
    client = independent_session_client
    resp = await client.get("/api/v1/executions", headers=scenario.alice)
    assert resp.status_code == 200
    body = resp.json()
    assert [e["id"] for e in body] == [scenario.a3, scenario.a2, scenario.a1]
    assert scenario.b1 not in [e["id"] for e in body]

    finished = body[-1]
    assert finished["status"] == "completed"
    assert finished["message_id"] == scenario.a1
    assert finished["conversation_id"] == scenario.alice_conv
    assert finished["selected_agent_id"] == "general_agent"
    assert finished["started_at"] and finished["completed_at"] and finished["created_at"]
    assert body[0]["status"] == "pending" and body[0]["completed_at"] is None

    bobs = await client.get("/api/v1/executions", headers=scenario.bob)
    assert [e["id"] for e in bobs.json()] == [scenario.b1]


async def test_list_is_keyset_paginated_and_filterable_by_conversation(
    independent_session_client, scenario
):
    client = independent_session_client
    first = await client.get("/api/v1/executions?limit=2", headers=scenario.alice)
    assert [e["id"] for e in first.json()] == [scenario.a3, scenario.a2]
    second = await client.get(
        f"/api/v1/executions?limit=2&before_id={scenario.a2}", headers=scenario.alice
    )
    assert [e["id"] for e in second.json()] == [scenario.a1]

    in_conv = await client.get(
        f"/api/v1/executions?conversation_id={scenario.alice_conv}", headers=scenario.alice
    )
    assert [e["id"] for e in in_conv.json()] == [scenario.a2, scenario.a1]


async def test_events_are_returned_in_order_with_timestamps_and_can_be_paged(
    independent_session_client, scenario
):
    client = independent_session_client
    resp = await client.get(f"/api/v1/executions/{scenario.a1}/events", headers=scenario.alice)
    assert resp.status_code == 200
    events = resp.json()
    assert [e["event_type"] for e in events] == [
        "execution_queued",
        "agent_selected",
        "execution_started",
        "tool_started",
        "tool_completed",
        "execution_completed",
    ]
    assert [e["sequence"] for e in events] == [1, 2, 3, 4, 5, 6]
    assert all(e["execution_id"] == scenario.a1 and e["created_at"] for e in events)
    assert events[4]["payload"]["result"] == "42"

    page = await client.get(
        f"/api/v1/executions/{scenario.a1}/events?after_sequence=2&limit=2",
        headers=scenario.alice,
    )
    assert [e["sequence"] for e in page.json()] == [3, 4]
    tail = await client.get(
        f"/api/v1/executions/{scenario.a1}/events?after_sequence=6", headers=scenario.alice
    )
    assert tail.json() == []


async def test_another_users_execution_is_indistinguishable_from_a_missing_one(
    independent_session_client, scenario
):
    client = independent_session_client
    missing = 999_999
    for target in (scenario.a1, missing):
        detail = await client.get(f"/api/v1/executions/{target}", headers=scenario.bob)
        events = await client.get(f"/api/v1/executions/{target}/events", headers=scenario.bob)
        assert detail.status_code == 404 and events.status_code == 404
        assert detail.json() == (
            await client.get(f"/api/v1/executions/{missing}", headers=scenario.bob)
        ).json()

    # Filtering by someone else's conversation reveals nothing either.
    foreign = await client.get(
        f"/api/v1/executions?conversation_id={scenario.alice_conv}", headers=scenario.bob
    )
    assert foreign.status_code == 404

    # The owner still sees it.
    own = await client.get(f"/api/v1/executions/{scenario.a1}", headers=scenario.alice)
    assert own.status_code == 200 and own.json()["id"] == scenario.a1


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/executions/0",
        "/api/v1/executions/2147483648",
        "/api/v1/executions/abc/events",
        "/api/v1/executions/1/events?after_sequence=-1",
        "/api/v1/executions/1/events?limit=201",
        "/api/v1/executions?limit=0",
        "/api/v1/executions?limit=101",
        "/api/v1/executions?before_id=0",
        "/api/v1/executions?conversation_id=2147483648",
    ],
)
async def test_out_of_range_parameters_are_rejected_not_sent_to_the_database(
    independent_session_client, scenario, path
):
    resp = await independent_session_client.get(path, headers=scenario.alice)
    assert resp.status_code == 422


async def test_events_stored_before_sanitization_existed_are_sanitized_when_read(
    independent_session_client, scenario
):
    """A legacy row written straight to the table with a raw payload."""
    leaked = "sk-or-v1-0123456789abcdef0123456789abcdef"
    factory = get_session_factory()
    async with factory() as session:
        await session.execute(
            text(
                "INSERT INTO execution_events (execution_id, sequence, event_type, payload) "
                "VALUES (:e, 50, 'tool_completed', CAST(:p AS jsonb))"
            ),
            {
                "e": scenario.a2,
                "p": json.dumps(
                    {
                        "tool_id": "calculator",
                        "arguments": {"api_key": leaked, "expression": "1+1"},
                        "result": f"echo {leaked}",
                        "system_prompt": "internal persona text",
                    }
                ),
            },
        )
        await session.commit()

    resp = await independent_session_client.get(
        f"/api/v1/executions/{scenario.a2}/events?after_sequence=2", headers=scenario.alice
    )
    assert resp.status_code == 200
    assert leaked not in resp.text and "internal persona text" not in resp.text
    payload = resp.json()[0]["payload"]
    assert payload["arguments"] == {"api_key": REDACTED, "expression": "1+1"}
    assert payload["system_prompt"] == REDACTED


async def test_sending_a_message_creates_an_execution_with_queued_and_agent_selected_events(
    independent_session_client, monkeypatch
):
    """End to end through POST /messages: the execution is linked to the
    assistant message and the authenticated user, and its first two
    events are durable before any worker runs."""
    client = independent_session_client

    class FakeAnalyzerLLMClient:
        def __init__(self, *args, **kwargs):
            pass

        async def complete(self, messages, temperature=None, model=None, max_tokens=None):
            return json.dumps(
                {
                    "task_category": "coding",
                    "complexity": "low",
                    "required_agents": [],
                    "required_tools": [],
                    "estimated_risk_level": "low",
                    "suggested_execution_steps": [],
                }
            ), LLMUsage()

    import app.services.chat_factory as chat_route

    monkeypatch.setattr(chat_route, "OpenRouterClient", FakeAnalyzerLLMClient)

    headers = await _login(client, "history_sender")
    conv_id = (await client.post("/api/v1/conversations", headers=headers, json={})).json()["id"]
    sent = await client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        headers=headers,
        json={"content": "write a function", "preferred_agent_id": "coder_agent"},
    )
    assert sent.status_code == 202
    message_id = sent.json()["id"]

    execution = (await client.get(f"/api/v1/executions/{message_id}", headers=headers)).json()
    assert execution["message_id"] == message_id
    assert execution["conversation_id"] == conv_id
    assert execution["status"] == "pending"
    assert execution["selected_agent_id"] == "coder_agent"

    events = (
        await client.get(f"/api/v1/executions/{message_id}/events", headers=headers)
    ).json()
    assert [(e["sequence"], e["event_type"]) for e in events] == [
        (1, "execution_queued"),
        (2, "agent_selected"),
    ]
    selected = events[1]["payload"]
    assert selected["agent_id"] == "coder_agent"
    assert selected["agent_selection"] == "manual"
    assert selected["model_selection"] == "automatic"
    assert selected["role"] == "primary"
    assert selected["model"] == execution["selected_model"]

    # Not visible to anyone else.
    other = await _login(client, "history_other")
    assert (
        await client.get(f"/api/v1/executions/{message_id}/events", headers=other)
    ).status_code == 404

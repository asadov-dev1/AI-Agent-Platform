"""Terminal-agent model API: auth/scope, allow-list, tool calls passed back,
usage metered, nothing executed server-side."""
import pytest
from sqlalchemy import select

from app.clients.llm.openrouter_client import OpenRouterClient
from app.domain.usages.models import UsageRecord as Usage
from tests.api.test_api_keys import _bearer, _mint
from tests.org_helpers import relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import register_and_login

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")
URL = "/api/v1/agent-runtime/complete"
TOOLS = [{"type": "function", "function": {"name": "read_file", "description": "Read a file",
                                            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}]


@pytest.fixture
def provider(monkeypatch):
    seen = []

    async def fake_post(self, payload):
        seen.append(payload)
        return {
            "choices": [{"message": {"content": "", "tool_calls": [{
                "id": "call_1", "type": "function",
                "function": {"name": "read_file", "arguments": "{\"path\": \"README.md\"}"}}]}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
        }

    monkeypatch.setattr(OpenRouterClient, "_post", fake_post)
    return seen


async def test_tool_call_round_trip_and_usage(client, db_session, provider):
    h = await register_and_login(client, "term_user")
    r = await client.post(URL, headers=h, json={
        "messages": [{"role": "system", "content": "You are a coding agent."}, {"role": "user", "content": "Read the readme"}],
        "tools": TOOLS, "session_id": "s1"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tool_calls"] == [{"id": "call_1", "name": "read_file", "arguments": {"path": "README.md"}}]
    assert provider[0]["tools"][0]["function"]["name"] == "read_file"
    usage = (await db_session.execute(select(Usage))).scalars().all()
    assert len(usage) == 1 and usage[0].total_tokens == 15


async def test_model_allow_list_and_scopes(client, db_session, provider):
    h = await register_and_login(client, "term_user2")
    bad = await client.post(URL, headers=h, json={"messages": [{"role": "user", "content": "x"}], "model": "evil/model"})
    assert bad.status_code == 422
    bad_tool = await client.post(URL, headers=h, json={"messages": [{"role": "user", "content": "x"}],
                                                       "tools": [{"type": "function", "function": {"name": "rm -rf"}}]})
    assert bad_tool.status_code == 422

    no_scope = await _mint(client, h)  # conversations only
    assert (await client.post(URL, headers=_bearer(no_scope["key"]), json={"messages": [{"role": "user", "content": "x"}]})).status_code == 403
    ok = await _mint(client, h, scopes=("runtime:write",))
    r = await client.post(URL, headers=_bearer(ok["key"]), json={"messages": [{"role": "user", "content": "x"}], "tools": TOOLS})
    assert r.status_code == 200, r.text


async def test_stream_emits_text_then_done_and_meters(client, db_session, monkeypatch):
    async def fake_stream(self, payload, on_text):
        await on_text.begin()
        await on_text.delta("Hel")
        await on_text.delta("lo")
        await on_text.end()
        return {"choices": [{"message": {"content": "Hello"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}}

    monkeypatch.setattr(OpenRouterClient, "_stream", fake_stream)
    monkeypatch.setattr(OpenRouterClient, "supports_streaming", True, raising=False)
    h = await register_and_login(client, "term_stream")
    r = await client.post("/api/v1/agent-runtime/stream", headers=h,
                          json={"messages": [{"role": "user", "content": "hi"}], "session_id": "s2"})
    assert r.status_code == 200, r.text
    text = r.text
    assert "event: delta" in text and "event: done" in text
    assert text.index("event: delta") < text.index("event: done")
    assert '"content":"Hello"' in text
    usage = (await db_session.execute(select(Usage))).scalars().all()
    assert len(usage) == 1 and usage[0].total_tokens == 7


async def test_stream_validates_before_streaming_and_status(client, provider):
    h = await register_and_login(client, "term_status")
    bad = await client.post("/api/v1/agent-runtime/stream", headers=h,
                            json={"messages": [{"role": "user", "content": "x"}], "model": "evil/model"})
    assert bad.status_code == 422
    st = await client.get("/api/v1/agent-runtime/status", headers=h)
    assert st.status_code == 200, st.text
    body = st.json()
    assert body["default_model"] and "quota" in body and isinstance(body["models"], list)

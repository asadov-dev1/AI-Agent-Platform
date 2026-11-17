"""Idempotency-Key on the POSTs that start executions: a retry returns
the first response and never launches a second execution."""
from sqlalchemy import func, select

from app.domain.conversations.models import Message
from app.domain.workflows.models import WorkflowRun
from tests.platform_helpers import fake_analyzer, register_and_login

import pytest

pytestmark = pytest.mark.usefixtures("approving_reviewer")

KEY = "retry-key-0123456789"


async def _conversation(client, headers) -> int:
    made = await client.post("/api/v1/conversations", json={}, headers=headers)
    assert made.status_code in (200, 201), made.text
    return made.json()["id"]


async def test_retried_message_send_is_deduplicated(client, db_session, monkeypatch):
    fake_analyzer(monkeypatch)
    h = await register_and_login(client, "idem_chat")
    cid = await _conversation(client, h)
    url = f"/api/v1/conversations/{cid}/messages"
    first = await client.post(url, json={"content": "hello", "preferred_agent_id": "general_agent"}, headers={**h, "Idempotency-Key": KEY})
    assert first.status_code == 202, first.text
    again = await client.post(url, json={"content": "hello", "preferred_agent_id": "general_agent"}, headers={**h, "Idempotency-Key": KEY})
    assert again.status_code == 202 and again.json()["id"] == first.json()["id"]
    count = await db_session.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == cid))
    assert count == 2  # one user message + one pending reply, not four

    # Same key, different body: a client bug, refused.
    misuse = await client.post(url, json={"content": "other", "preferred_agent_id": "general_agent"}, headers={**h, "Idempotency-Key": KEY})
    assert misuse.status_code == 422, misuse.text
    # Another user with the same key is a different request entirely.
    other = await register_and_login(client, "idem_chat_b")
    ocid = await _conversation(client, other)
    theirs = await client.post(f"/api/v1/conversations/{ocid}/messages", json={"content": "hello", "preferred_agent_id": "general_agent"},
                               headers={**other, "Idempotency-Key": KEY})
    assert theirs.status_code == 202 and theirs.json()["id"] != first.json()["id"]
    # Without a key nothing changes.
    plain = await client.post(url, json={"content": "hello", "preferred_agent_id": "general_agent"}, headers=h)
    assert plain.status_code in (202, 409, 429)


async def test_failed_first_attempt_releases_the_key(client, monkeypatch):
    fake_analyzer(monkeypatch)
    h = await register_and_login(client, "idem_fail")
    missing = await client.post("/api/v1/conversations/999999/messages", json={"content": "hi", "preferred_agent_id": "general_agent"},
                                headers={**h, "Idempotency-Key": KEY})
    assert missing.status_code == 404
    cid = await _conversation(client, h)
    # The key was released, so it now works for a valid request (different op scope anyway).
    ok = await client.post(f"/api/v1/conversations/{cid}/messages", json={"content": "hi", "preferred_agent_id": "general_agent"},
                           headers={**h, "Idempotency-Key": KEY})
    assert ok.status_code == 202, ok.text
    bad = await client.post(f"/api/v1/conversations/{cid}/messages", json={"content": "hi", "preferred_agent_id": "general_agent"},
                            headers={**h, "Idempotency-Key": "short"})
    assert bad.status_code == 422


async def test_retried_workflow_run_is_deduplicated(client, db_session):
    h = await register_and_login(client, "idem_wf")
    wf = (await client.post("/api/v1/workflows", json={"name": "w", "definition": {"steps": [
        {"id": "a", "agent_id": "research_agent", "prompt": "hi"}]}}, headers=h)).json()
    url = f"/api/v1/workflows/{wf['id']}/runs"
    first = await client.post(url, json={"input": "x"}, headers={**h, "Idempotency-Key": KEY})
    assert first.status_code == 202, first.text
    again = await client.post(url, json={"input": "x"}, headers={**h, "Idempotency-Key": KEY})
    assert again.status_code == 202 and again.json()["id"] == first.json()["id"]
    runs = await db_session.scalar(select(func.count()).select_from(WorkflowRun).where(WorkflowRun.workflow_id == wf["id"]))
    assert runs == 1

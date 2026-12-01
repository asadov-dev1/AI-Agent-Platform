"""Project context and agent setup: owner-validated config, project
defaults applied to sends that name no agent, explicit choice still wins,
and a conversation can be looked up (owner only) to learn its project."""
from sqlalchemy import select

from app.domain.conversations.models import ExecutionEvent, Message
from app.workers.tasks import format_project_context
from tests.platform_helpers import fake_analyzer, register_and_login

import pytest

pytestmark = pytest.mark.usefixtures("approving_reviewer")


async def _project(client, headers) -> int:
    ws = await client.post("/api/v1/workspaces", json={"name": "ws-setup"}, headers=headers)
    assert ws.status_code == 201, ws.text
    pr = await client.post(f"/api/v1/projects?workspace_id={ws.json()['id']}", json={"name": "Launch"}, headers=headers)
    assert pr.status_code == 201, pr.text
    return pr.json()["id"]


async def test_project_config_validation_and_owner_only(client):
    h = await register_and_login(client, "proj_setup")
    other = await register_and_login(client, "proj_setup_b")
    pid = await _project(client, h)
    ok = await client.patch(f"/api/v1/projects/{pid}", headers=h, json={
        "instructions": "  Audience: CFOs. Be concise.  ", "default_agent_id": "writer_agent"})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["instructions"] == "Audience: CFOs. Be concise."
    assert body["default_agent_id"] == "writer_agent" and body["default_model"] is None
    # Fields not sent are unchanged; "" clears.
    renamed = await client.patch(f"/api/v1/projects/{pid}", headers=h, json={"name": "Launch 2"})
    assert renamed.json()["default_agent_id"] == "writer_agent"
    assert (await client.patch(f"/api/v1/projects/{pid}", headers=h, json={"default_agent_id": "nope"})).status_code == 422
    assert (await client.patch(f"/api/v1/projects/{pid}", headers=h, json={"default_model": "evil/model"})).status_code == 422
    assert (await client.patch(f"/api/v1/projects/{pid}", headers=h, json={"instructions": "x" * 8001})).status_code == 422
    assert (await client.patch(f"/api/v1/projects/{pid}", headers=other, json={"instructions": "pwn"})).status_code == 404
    cleared = await client.patch(f"/api/v1/projects/{pid}", headers=h, json={"instructions": ""})
    assert cleared.json()["instructions"] is None


async def test_project_default_agent_applies_and_manual_wins(client, db_session, monkeypatch):
    fake_analyzer(monkeypatch)
    h = await register_and_login(client, "proj_default")
    other = await register_and_login(client, "proj_default_b")
    pid = await _project(client, h)
    await client.patch(f"/api/v1/projects/{pid}", headers=h, json={"default_agent_id": "writer_agent"})
    conv = await client.post(f"/api/v1/conversations?project_id={pid}", json={}, headers=h)
    cid = conv.json()["id"]

    got = await client.get(f"/api/v1/conversations/{cid}", headers=h)
    assert got.status_code == 200 and got.json()["project_id"] == pid
    assert (await client.get(f"/api/v1/conversations/{cid}", headers=other)).status_code == 404

    sent = await client.post(f"/api/v1/conversations/{cid}/messages", json={"content": "draft a memo"}, headers=h)
    assert sent.status_code == 202, sent.text
    reply = await db_session.get(Message, sent.json()["id"])
    assert reply.selected_agent_id == "writer_agent"
    event = (await db_session.execute(select(ExecutionEvent).where(
        ExecutionEvent.execution_id == reply.id, ExecutionEvent.event_type == "agent_selected"))).scalar_one()
    assert event.payload["agent_selection"] == "project_default"


async def test_manual_agent_overrides_project_default(client, db_session, monkeypatch):
    fake_analyzer(monkeypatch)
    h = await register_and_login(client, "proj_manual")
    pid = await _project(client, h)
    await client.patch(f"/api/v1/projects/{pid}", headers=h, json={"default_agent_id": "writer_agent"})
    cid = (await client.post(f"/api/v1/conversations?project_id={pid}", json={}, headers=h)).json()["id"]
    sent = await client.post(f"/api/v1/conversations/{cid}/messages",
                             json={"content": "fix code", "preferred_agent_id": "coder_agent"}, headers=h)
    reply = await db_session.get(Message, sent.json()["id"])
    assert reply.selected_agent_id == "coder_agent"


def test_project_context_is_delimited_and_bounded():
    text = format_project_context("Launch", "Be concise. " * 10_000)
    assert text.startswith("Project context:") and "<project name='Launch'>" in text
    assert text.endswith("</project>") and len(text) < 60_000

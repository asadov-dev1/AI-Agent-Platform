"""Rename and delete a conversation: owner only, refused while a reply is
still running, and usage (quota/billing) survives the delete."""
from sqlalchemy import func, select, update

from app.domain.conversations.models import Execution, Message
from app.domain.usages.models import UsageRecord
from tests.platform_helpers import fake_analyzer, register_and_login

import pytest

pytestmark = pytest.mark.usefixtures("approving_reviewer")


async def _conversation(client, headers) -> int:
    made = await client.post("/api/v1/conversations", json={}, headers=headers)
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def test_rename_owner_only(client):
    h = await register_and_login(client, "conv_rename")
    other = await register_and_login(client, "conv_rename_b")
    cid = await _conversation(client, h)
    ok = await client.patch(f"/api/v1/conversations/{cid}", json={"title": "  Trip plan  "}, headers=h)
    assert ok.status_code == 200 and ok.json()["title"] == "Trip plan", ok.text
    cleared = await client.patch(f"/api/v1/conversations/{cid}", json={"title": "   "}, headers=h)
    assert cleared.json()["title"] is None
    assert (await client.patch(f"/api/v1/conversations/{cid}", json={"title": "x"}, headers=other)).status_code == 404
    assert (await client.patch(f"/api/v1/conversations/{cid}", json={"title": "x" * 256}, headers=h)).status_code == 422


async def test_delete_refuses_running_reply_and_keeps_usage(client, db_session, monkeypatch):
    fake_analyzer(monkeypatch)
    h = await register_and_login(client, "conv_delete")
    other = await register_and_login(client, "conv_delete_b")
    cid = await _conversation(client, h)
    sent = await client.post(f"/api/v1/conversations/{cid}/messages",
                             json={"content": "hello", "preferred_agent_id": "general_agent"}, headers=h)
    assert sent.status_code == 202, sent.text
    reply_id = sent.json()["id"]

    assert (await client.delete(f"/api/v1/conversations/{cid}", headers=other)).status_code == 404
    busy = await client.delete(f"/api/v1/conversations/{cid}", headers=h)
    assert busy.status_code == 409, busy.text

    owner = (await client.get("/api/v1/auth/me", headers=h)).json()["id"]
    await db_session.execute(update(Execution).where(Execution.conversation_id == cid).values(status="completed"))
    db_session.add(UsageRecord(user_id=owner, conversation_id=cid, message_id=reply_id, model_id="m",
                               input_tokens=5, output_tokens=7, total_tokens=12, cost_usd="0.000100"))
    await db_session.commit()

    gone = await client.delete(f"/api/v1/conversations/{cid}", headers=h)
    assert gone.status_code == 204, gone.text
    assert (await client.get(f"/api/v1/conversations/{cid}/messages", headers=h)).status_code == 404
    db_session.expire_all()
    assert await db_session.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == cid)) == 0
    usage = (await db_session.execute(select(UsageRecord).where(UsageRecord.user_id == owner))).scalars().all()
    assert len(usage) == 1 and usage[0].total_tokens == 12 and usage[0].conversation_id is None and usage[0].message_id is None

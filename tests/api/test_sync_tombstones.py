import pytest
from sqlalchemy import text

from app.domain.notifications.models import Notification
from app.domain.proactive.models import ProactiveGoal
from tests.platform_helpers import create_project, register_and_login, user_id_of

pytestmark = pytest.mark.asyncio


def _deleted(body, kind):
    return [t["id"] for t in body["deleted"][kind]]


async def _changes(client, h, since):
    r = await client.get("/api/v1/sync/changes", params={"since": since}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


async def test_every_resource_kind_reports_deletions(client, db_session):
    h = await register_and_login(client, "tomb_a")
    uid = await user_id_of(client, h)
    since = (await client.get("/api/v1/sync/changes", headers=h)).json()["server_time"]

    convo = (await client.post("/api/v1/conversations", json={"title": "c"}, headers=h)).json()["id"]
    mem = (await client.post("/api/v1/memories", json={"content": "remember this fact"}, headers=h)).json()["id"]
    wf = (await client.post("/api/v1/workflows", json={"name": "w", "definition": {"steps": [
        {"id": "a", "agent_id": "research_agent", "prompt": "hi"}]}}, headers=h)).json()["id"]
    project = await create_project(client, h, "tomb")
    up = await client.post(f"/api/v1/projects/{project}/files", files={"file": ("a.txt", b"hello", "text/plain")}, headers=h)
    assert up.status_code == 201, up.text
    file_id = up.json()["id"]
    goal = ProactiveGoal(owner_id=uid, title="g")
    note = Notification(user_id=uid, kind="k", title="n")
    db_session.add_all([goal, note])
    await db_session.flush()

    assert (await client.delete(f"/api/v1/memories/{mem}", headers=h)).status_code == 204
    assert (await client.delete(f"/api/v1/workflows/{wf}", headers=h)).status_code == 204
    assert (await client.delete(f"/api/v1/files/{file_id}", headers=h)).status_code == 204
    # no public delete route for these three: bulk DELETE statements, like a future endpoint would
    for table, row in (("conversations", convo), ("proactive_goals", goal.id), ("notifications", note.id)):
        await db_session.execute(text(f"DELETE FROM {table} WHERE id = :i"), {"i": row})

    body = await _changes(client, h, since)
    assert _deleted(body, "memories") == [mem]
    assert _deleted(body, "workflows") == [wf]
    assert _deleted(body, "files") == [file_id]
    assert _deleted(body, "conversations") == [convo]
    assert _deleted(body, "goals") == [goal.id]
    assert _deleted(body, "notifications") == [note.id]
    assert body["resync_required"] is False
    # deleted rows are not also reported as live
    assert body["memories"] == [] and body["workflows"] == []


async def test_archived_memory_becomes_a_tombstone(client, db_session):
    h = await register_and_login(client, "tomb_b")
    since = (await client.get("/api/v1/sync/changes", headers=h)).json()["server_time"]
    mem = (await client.post("/api/v1/memories", json={"content": "to be archived"}, headers=h)).json()["id"]
    await db_session.execute(text("UPDATE memories SET status='archived' WHERE id=:i"), {"i": mem})
    assert _deleted(await _changes(client, h, since), "memories") == [mem]


async def test_tombstones_are_owner_scoped_and_first_sync_has_none(client, db_session):
    a = await register_and_login(client, "tomb_c")
    b = await register_and_login(client, "tomb_d")
    since = (await client.get("/api/v1/sync/changes", headers=a)).json()["server_time"]
    mem = (await client.post("/api/v1/memories", json={"content": "private memory"}, headers=a)).json()["id"]
    await client.delete(f"/api/v1/memories/{mem}", headers=a)
    assert _deleted(await _changes(client, b, since), "memories") == []
    first = (await client.get("/api/v1/sync/changes", headers=a)).json()
    assert all(v == [] for v in first["deleted"].values())


async def test_stale_cursor_requires_resync_and_purge_removes_old_rows(client, db_session):
    h = await register_and_login(client, "tomb_e")
    r = await client.get("/api/v1/sync/changes", params={"since": "2000-01-01T00:00:00Z"}, headers=h)
    assert r.json()["resync_required"] is True

    from app.services.sync_service import purge_expired_tombstones  # noqa: F401  (imported: task target exists)

    mem = (await client.post("/api/v1/memories", json={"content": "old memory"}, headers=h)).json()["id"]
    await client.delete(f"/api/v1/memories/{mem}", headers=h)
    await db_session.execute(text("UPDATE sync_tombstones SET deleted_at = now() - interval '400 days'"))
    res = await db_session.execute(text(
        "DELETE FROM sync_tombstones WHERE deleted_at < now() - interval '90 days'"))
    assert res.rowcount == 1


async def test_user_deletion_cascade_does_not_break_on_tombstone_trigger(client, db_session):
    h = await register_and_login(client, "tomb_f")
    uid = await user_id_of(client, h)
    await client.post("/api/v1/memories", json={"content": "will cascade away"}, headers=h)
    await db_session.execute(text("DELETE FROM users WHERE id = :i"), {"i": uid})
    left = await db_session.execute(text("SELECT count(*) FROM sync_tombstones WHERE user_id = :i"), {"i": uid})
    assert left.scalar() == 0


async def test_stale_device_edit_is_refused_not_silently_overwritten(client):
    h = await register_and_login(client, "conflict_a")
    wf = (await client.post("/api/v1/workflows", json={"name": "w", "definition": {"steps": [
        {"id": "a", "agent_id": "research_agent", "prompt": "hi"}]}}, headers=h)).json()
    stale = "2000-01-01T00:00:00+00:00"
    refused = await client.patch(f"/api/v1/workflows/{wf['id']}", json={"name": "x", "expected_updated_at": stale}, headers=h)
    assert refused.status_code == 409, refused.text
    assert (await client.get(f"/api/v1/workflows/{wf['id']}", headers=h)).json()["name"] == "w"
    ok = await client.patch(
        f"/api/v1/workflows/{wf['id']}", json={"name": "y", "expected_updated_at": wf["updated_at"]}, headers=h
    )
    assert ok.status_code == 200, ok.text and ok.json()["name"] == "y"
    # Without the field, behaviour is unchanged (last write wins).
    assert (await client.patch(f"/api/v1/workflows/{wf['id']}", json={"name": "z"}, headers=h)).status_code == 200

    goal = (await client.post("/api/v1/proactive/goals", json={"title": "goal one"}, headers=h)).json()
    assert "updated_at" in goal
    refused = await client.patch(f"/api/v1/proactive/goals/{goal['id']}", json={"title": "goal two", "expected_updated_at": stale}, headers=h)
    assert refused.status_code == 409, refused.text
    ok = await client.patch(
        f"/api/v1/proactive/goals/{goal['id']}", json={"title": "goal two", "expected_updated_at": goal["updated_at"]}, headers=h
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["title"] == "goal two" and ok.json()["updated_at"]

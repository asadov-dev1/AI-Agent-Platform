"""Unified memory: scopes, tiers, epistemic rules, versioning, conflicts,
retention, settings, export, and isolation between users."""
from datetime import datetime, timedelta, timezone

import pytest

from app.clients.embedding_client import EmbeddingClient
from app.domain.memory.models import EMBEDDING_DIMENSIONS
from app.services.memory_service import MemoryDisabledError, MemoryService
from tests.platform_helpers import register_and_login, user_id_of

TOPICS = ["coffee", "python", "paris", "football", "kubernetes"]


def topic_vector(value: str) -> list[float]:
    vector = [0.0] * EMBEDDING_DIMENSIONS
    for index, topic in enumerate(TOPICS):
        if topic in value.lower():
            vector[index] = 1.0
    if not any(vector):
        vector[100] = 1.0
    return vector


@pytest.fixture
def embeddings(monkeypatch):
    async def embed(self, value):
        return topic_vector(value)

    monkeypatch.setattr(EmbeddingClient, "embed", embed)


async def make_project(client, headers, workspace_id=None, name="p"):
    if workspace_id is None:
        ws = await client.post("/api/v1/workspaces", json={"name": f"ws-{name}"}, headers=headers)
        assert ws.status_code == 201, ws.text
        workspace_id = ws.json()["id"]
    project = await client.post(
        f"/api/v1/projects?workspace_id={workspace_id}", json={"name": name}, headers=headers
    )
    assert project.status_code == 201, project.text
    return workspace_id, project.json()["id"]


async def create(client, headers, content, **fields):
    response = await client.post("/api/v1/memories", json={"content": content, **fields}, headers=headers)
    assert response.status_code in (200, 201), response.text
    return response.json()


async def search_ids(service, uid, query, **kw):
    return sorted(h.memory.content for h in await service.search(uid, query, **kw))


async def test_scopes_decide_where_a_memory_is_recalled(client, db_session, embeddings):
    headers = await register_and_login(client, "v2_scopes")
    uid = await user_id_of(client, headers)
    ws1, p1 = await make_project(client, headers, name="one")
    _, p1b = await make_project(client, headers, workspace_id=ws1, name="one-b")
    ws2, p2 = await make_project(client, headers, name="two")

    await create(client, headers, "User wide: coffee fan")
    await create(client, headers, "Project one only: coffee grinder", project_id=p1)
    await create(client, headers, "Workspace one: coffee budget", scope="workspace", workspace_id=ws1)
    await create(client, headers, "Agent only: coffee persona", scope="agent", agent_id="writer_agent")

    service = MemoryService(db_session)
    assert await search_ids(service, uid, "coffee") == ["User wide: coffee fan"]
    assert await search_ids(service, uid, "coffee", project_id=p1) == [
        "Project one only: coffee grinder", "User wide: coffee fan", "Workspace one: coffee budget",
    ]
    # A sibling project in the same workspace sees workspace memory but not project one's.
    assert await search_ids(service, uid, "coffee", project_id=p1b) == [
        "User wide: coffee fan", "Workspace one: coffee budget",
    ]
    # A project in another workspace sees neither.
    assert await search_ids(service, uid, "coffee", project_id=p2) == ["User wide: coffee fan"]
    # Agent-scoped memory is visible only to that agent.
    assert "Agent only: coffee persona" in await search_ids(service, uid, "coffee", agent_id="writer_agent")
    assert "Agent only: coffee persona" not in await search_ids(service, uid, "coffee", agent_id="coder_agent")


async def test_scope_validation_and_membership(client):
    owner = await register_and_login(client, "v2_scope_owner")
    stranger = await register_and_login(client, "v2_scope_stranger")
    ws, project = await make_project(client, owner)

    bad = [
        {"scope": "user", "project_id": project},
        {"scope": "project"},
        {"scope": "workspace", "workspace_id": ws, "project_id": project},
        {"scope": "agent"},
        {"scope": "agent", "agent_id": "bad id!"},
    ]
    for body in bad:
        response = await client.post("/api/v1/memories", json={"content": "x memory", **body}, headers=owner)
        assert response.status_code == 422, body
    # Not a member of that project / workspace -> not found, nothing stored.
    for body in ({"project_id": project}, {"scope": "workspace", "workspace_id": ws}):
        response = await client.post("/api/v1/memories", json={"content": "sneaky", **body}, headers=stranger)
        assert response.status_code == 404
    assert (await client.get("/api/v1/memories", headers=stranger)).json() == []


async def test_edits_keep_history_and_versions_can_be_restored(client, embeddings):
    headers = await register_and_login(client, "v2_versions")
    memory = await create(client, headers, "The team uses Python 3.12", kind="fact")
    assert memory["version"] == 1

    edited = await client.patch(
        f"/api/v1/memories/{memory['id']}", json={"content": "The team uses Python 3.14"}, headers=headers
    )
    assert edited.status_code == 200 and edited.json()["version"] == 2
    assert edited.json()["has_embedding"] is True

    detail = (await client.get(f"/api/v1/memories/{memory['id']}", headers=headers)).json()
    assert [(v["version"], v["content"]) for v in detail["versions"]] == [(1, "The team uses Python 3.12")]
    assert detail["sources"][0]["source_type"] == "manual"

    restored = await client.post(f"/api/v1/memories/{memory['id']}/versions/1/restore", headers=headers)
    assert restored.status_code == 200
    assert restored.json()["content"] == "The team uses Python 3.12" and restored.json()["version"] == 3
    detail = (await client.get(f"/api/v1/memories/{memory['id']}", headers=headers)).json()
    assert [v["version"] for v in detail["versions"]] == [2, 1]  # nothing lost
    assert (await client.post(f"/api/v1/memories/{memory['id']}/versions/9/restore", headers=headers)).status_code == 404

    # Editing into text another memory already has is refused.
    await create(client, headers, "Totally different note")
    clash = await client.patch(
        f"/api/v1/memories/{memory['id']}", json={"content": "totally  different NOTE"}, headers=headers
    )
    assert clash.status_code == 409
    assert (await client.patch(f"/api/v1/memories/{memory['id']}", json={}, headers=headers)).status_code == 422


async def test_uncertain_claims_never_become_facts_without_the_user(client, db_session):
    headers = await register_and_login(client, "v2_epistemics")
    uid = await user_id_of(client, headers)
    service = MemoryService(db_session)

    memory, _ = await service.save(
        uid, "The migration probably finishes next week", kind="fact", source="agent", certainty="uncertain",
        confidence=0.99,
    )
    assert (memory.kind, memory.certainty, memory.confidence) == ("note", "uncertain", 0.5)

    # The user cannot label it a fact while it is unconfirmed...
    refused = await client.patch(f"/api/v1/memories/{memory.id}", json={"kind": "fact"}, headers=headers)
    assert refused.status_code == 422
    # ...an agent cannot raise certainty...
    from app.core.exceptions import ValidationAppError

    with pytest.raises(ValidationAppError):
        await service.update(uid, memory.id, certainty="stated", changed_by="agent")
    # ...only the user's explicit confirmation does.
    confirmed = await client.post(f"/api/v1/memories/{memory.id}/confirm", headers=headers)
    assert confirmed.status_code == 200
    assert (confirmed.json()["certainty"], confirmed.json()["confidence"]) == ("stated", 1.0)
    ok = await client.patch(f"/api/v1/memories/{memory.id}", json={"kind": "fact"}, headers=headers)
    assert ok.status_code == 200 and ok.json()["kind"] == "fact"
    detail = (await client.get(f"/api/v1/memories/{memory.id}", headers=headers)).json()
    assert detail["versions"][-1]["certainty"] == "uncertain"  # the history says what it used to be


async def test_archive_hides_from_recall_but_keeps_the_memory(client, db_session):
    headers = await register_and_login(client, "v2_archive")
    uid = await user_id_of(client, headers)
    memory = await create(client, headers, "Likes oat milk in tea")
    assert (await client.post(f"/api/v1/memories/{memory['id']}/archive", headers=headers)).json()["status"] == "archived"
    assert await search_ids(MemoryService(db_session), uid, "oat milk") == []
    assert (await client.get("/api/v1/memories", headers=headers)).json() == []
    assert len((await client.get("/api/v1/memories?status=archived", headers=headers)).json()) == 1
    assert (await client.post(f"/api/v1/memories/{memory['id']}/restore", headers=headers)).json()["status"] == "active"
    assert await search_ids(MemoryService(db_session), uid, "oat milk") == ["Likes oat milk in tea"]


async def test_contradictions_are_flagged_and_resolution_supersedes_not_deletes(client, db_session):
    headers = await register_and_login(client, "v2_conflicts")
    uid = await user_id_of(client, headers)
    first = await create(client, headers, "The user likes strong coffee")
    second = await create(client, headers, "The user does not like strong coffee")

    conflicts = (await client.get("/api/v1/memories/conflicts", headers=headers)).json()
    assert len(conflicts) == 1 and "negates" in conflicts[0]["reason"]
    assert {conflicts[0]["first"]["id"], conflicts[0]["second"]["id"]} == {first["id"], second["id"]}
    assert (await client.get(f"/api/v1/memories/{first['id']}", headers=headers)).json()["open_conflicts"]
    overview = (await client.get("/api/v1/memories/overview", headers=headers)).json()
    assert overview["open_conflicts"] == 1 and overview["by_status"]["active"] == 2

    resolve = await client.post(
        f"/api/v1/memories/conflicts/{conflicts[0]['id']}/resolve",
        json={"resolution": "keep_second"}, headers=headers,
    )
    assert resolve.status_code == 200 and resolve.json()["status"] == "resolved"
    assert await search_ids(MemoryService(db_session), uid, "strong coffee") == [
        "The user does not like strong coffee"
    ]
    history = (await client.get("/api/v1/memories?status=superseded", headers=headers)).json()
    assert [(m["id"], m["superseded_by_id"]) for m in history] == [(first["id"], second["id"])]
    # Closed conflicts cannot be resolved twice; superseded memories are history, not editable.
    again = await client.post(
        f"/api/v1/memories/conflicts/{conflicts[0]['id']}/resolve", json={"resolution": "dismiss"}, headers=headers
    )
    assert again.status_code == 409
    edit = await client.patch(f"/api/v1/memories/{first['id']}", json={"content": "x y z"}, headers=headers)
    assert edit.status_code == 409


async def test_dismissing_a_conflict_changes_nothing(client):
    headers = await register_and_login(client, "v2_dismiss")
    await create(client, headers, "Deploys use 3 replicas")
    await create(client, headers, "Deploys use 5 replicas")
    conflict = (await client.get("/api/v1/memories/conflicts", headers=headers)).json()[0]
    assert "values" in conflict["reason"]
    done = await client.post(
        f"/api/v1/memories/conflicts/{conflict['id']}/resolve", json={"resolution": "keep_both"}, headers=headers
    )
    assert done.json()["status"] == "dismissed"
    assert len((await client.get("/api/v1/memories", headers=headers)).json()) == 2
    assert (await client.get("/api/v1/memories/conflicts", headers=headers)).json() == []


async def test_short_term_memories_expire_and_are_not_recalled(client, db_session):
    headers = await register_and_login(client, "v2_expiry")
    uid = await user_id_of(client, headers)
    created = await create(client, headers, "Currently debugging the billing queue", tier="short_term")
    assert created["expires_at"] is not None
    expires = datetime.fromisoformat(created["expires_at"])
    assert timedelta(hours=70) < expires - datetime.now(timezone.utc) < timedelta(hours=73)

    # Expire it: even before any sweep, recall ignores it.
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    await client.patch(f"/api/v1/memories/{created['id']}", json={"expires_at": past}, headers=headers)
    service = MemoryService(db_session)
    assert await search_ids(service, uid, "billing queue") == []
    # Consolidation archives it (recoverable), it is not deleted.
    from app.services.memory_intelligence_service import MemoryIntelligenceService

    report = await MemoryIntelligenceService(db_session).consolidate(uid)
    assert report.expired_archived == 1
    archived = (await client.get("/api/v1/memories?status=archived", headers=headers)).json()
    assert [m["id"] for m in archived] == [created["id"]]


async def test_user_can_turn_memory_off_and_agents_obey(client, db_session):
    headers = await register_and_login(client, "v2_settings")
    uid = await user_id_of(client, headers)
    assert (await client.get("/api/v1/memories/settings", headers=headers)).json()["enabled"] is True
    updated = await client.put(
        "/api/v1/memories/settings",
        json={"enabled": False, "auto_extract": False, "episodic_retention_days": 30}, headers=headers,
    )
    assert updated.json()["enabled"] is False and updated.json()["episodic_retention_days"] == 30
    service = MemoryService(db_session)
    with pytest.raises(MemoryDisabledError):
        await service.save(uid, "An agent wants to remember this", source="agent")
    assert await service.recall_for_prompt(uid, "agent remember", None) == []
    # The user's own explicit saves still work.
    assert (await client.post("/api/v1/memories", json={"content": "Typed by me"}, headers=headers)).status_code == 201
    cleared = await client.put(
        "/api/v1/memories/settings", json={"enabled": True, "clear_episodic_retention": True}, headers=headers
    )
    assert cleared.json()["episodic_retention_days"] is None
    assert (await client.put("/api/v1/memories/settings", json={"short_term_ttl_hours": 0}, headers=headers)).status_code == 422


async def test_change_scope_is_validated(client, db_session):
    headers = await register_and_login(client, "v2_move")
    ws, project = await make_project(client, headers)
    memory = await create(client, headers, "Moves between scopes")
    moved = await client.put(
        f"/api/v1/memories/{memory['id']}/scope", json={"scope": "project", "project_id": project}, headers=headers
    )
    assert moved.status_code == 200 and (moved.json()["scope"], moved.json()["project_id"]) == ("project", project)
    back = await client.put(f"/api/v1/memories/{memory['id']}/scope", json={"scope": "user"}, headers=headers)
    assert (back.json()["scope"], back.json()["project_id"]) == ("user", None)
    invalid = await client.put(f"/api/v1/memories/{memory['id']}/scope", json={"scope": "project"}, headers=headers)
    assert invalid.status_code == 422


async def test_export_covers_everything_and_delete_all_removes_the_graph_too(client):
    headers = await register_and_login(client, "v2_export")
    memory = await create(client, headers, "Exportable decision", kind="decision")
    await client.patch(f"/api/v1/memories/{memory['id']}", json={"content": "Exportable decision v2"}, headers=headers)
    entity = await client.post(
        "/api/v1/knowledge/entities", json={"name": "Atlas", "type": "project"}, headers=headers
    )
    assert entity.status_code == 201

    export = await client.get("/api/v1/memories/export", headers=headers)
    assert export.status_code == 200
    assert "attachment" in export.headers["content-disposition"]
    data = export.json()
    assert data["format"] == "ai-agent-platform.memory-export.v1"
    assert data["memories"][0]["content"] == "Exportable decision v2"
    assert data["memories"][0]["versions"][0]["content"] == "Exportable decision"
    assert data["memories"][0]["sources"][0]["type"] == "manual"
    assert [e["name"] for e in data["entities"]] == ["Atlas"]

    assert (await client.delete("/api/v1/memories?confirm=true", headers=headers)).status_code == 204
    assert (await client.get("/api/v1/knowledge/entities", headers=headers)).json() == []
    assert (await client.get("/api/v1/memories/export", headers=headers)).json()["memories"] == []


async def test_new_endpoints_never_cross_users(client):
    alice = await register_and_login(client, "v2_iso_alice")
    bob = await register_and_login(client, "v2_iso_bob")
    mem = await create(client, alice, "Alice only secret preference", kind="preference")
    await create(client, alice, "Alice does not drink tea")
    await create(client, alice, "Alice drinks tea")

    mid = mem["id"]
    assert (await client.get(f"/api/v1/memories/{mid}", headers=bob)).status_code == 404
    assert (await client.patch(f"/api/v1/memories/{mid}", json={"content": "hacked"}, headers=bob)).status_code == 404
    for action in ("confirm", "archive", "restore", "versions/1/restore"):
        assert (await client.post(f"/api/v1/memories/{mid}/{action}", headers=bob)).status_code == 404, action
    assert (await client.put(f"/api/v1/memories/{mid}/scope", json={"scope": "user"}, headers=bob)).status_code == 404

    alice_conflict = (await client.get("/api/v1/memories/conflicts", headers=alice)).json()[0]["id"]
    assert (await client.get("/api/v1/memories/conflicts", headers=bob)).json() == []
    assert (await client.post(
        f"/api/v1/memories/conflicts/{alice_conflict}/resolve", json={"resolution": "dismiss"}, headers=bob
    )).status_code == 404
    assert (await client.get("/api/v1/memories/export", headers=bob)).json()["memories"] == []
    assert (await client.get("/api/v1/memories/overview", headers=bob)).json()["memories"] == 0
    assert (await client.post(
        "/api/v1/memories/ingest", json={"source_type": "goal_run", "source_id": 1}, headers=bob
    )).status_code == 404
    assert (await client.get(f"/api/v1/memories/{mid}", headers=alice)).status_code == 200


async def test_hybrid_search_reports_why_each_memory_matched(client, db_session, embeddings):
    headers = await register_and_login(client, "v2_hybrid")
    await create(client, headers, "Runs kubernetes clusters at work")
    await create(client, headers, "Hobby: football on weekends")
    hits = (
        await client.post("/api/v1/memories/search", json={"query": "kubernetes"}, headers=headers)
    ).json()
    assert [h["memory"]["content"] for h in hits] == ["Runs kubernetes clusters at work"]
    hit = hits[0]
    assert set(hit["matched_by"]) == {"semantic", "text"}
    assert 0 < hit["relevance"] <= 1 and hit["freshness"] == pytest.approx(1.0, abs=0.01)
    filtered = await client.post(
        "/api/v1/memories/search", json={"query": "kubernetes", "kinds": ["decision"]}, headers=headers
    )
    assert filtered.json() == []



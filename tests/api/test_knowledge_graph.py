"""Knowledge graph: entities, relations, provenance, bounded traversal,
paths, relationship-based retrieval, and isolation."""
import pytest

from app.services.memory_service import MemoryService
from tests.api.test_memory_v2 import make_project
from tests.platform_helpers import register_and_login, user_id_of


async def entity(client, headers, name, type="concept", **extra):
    response = await client.post(
        "/api/v1/knowledge/entities", json={"name": name, "type": type, **extra}, headers=headers
    )
    assert response.status_code == 201, response.text
    return response.json()


async def relate(client, headers, source, target, kind="depends_on"):
    response = await client.post(
        "/api/v1/knowledge/relations",
        json={"source_entity_id": source["id"], "target_entity_id": target["id"], "relation_type": kind},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_entities_are_deduplicated_by_name_and_type(client):
    headers = await register_and_login(client, "kg_dedupe")
    first = await entity(client, headers, "  PostgreSQL ", "technology", description="Database")
    again = await entity(client, headers, "postgresql", "technology", description="A longer description")
    assert again["id"] == first["id"] and again["description"] == "A longer description"
    other_type = await entity(client, headers, "PostgreSQL", "concept")
    assert other_type["id"] != first["id"]
    detail = (await client.get(f"/api/v1/knowledge/entities/{first['id']}", headers=headers)).json()
    assert detail["entity"]["certainty"] == "stated"
    assert [s["source_type"] for s in detail["sources"]] == ["manual"]  # one evidence row, not two

    for bad in ({"name": "x"}, {"name": "ok name", "type": "bogus"}, {"name": "ok name", "extra": 1}):
        assert (await client.post("/api/v1/knowledge/entities", json=bad, headers=headers)).status_code == 422


async def test_relations_validation_and_provenance(client):
    headers = await register_and_login(client, "kg_relations")
    atlas, db = await entity(client, headers, "Atlas", "project"), await entity(client, headers, "Postgres", "technology")
    relation = await relate(client, headers, atlas, db, "Depends On")
    assert relation["relation_type"] == "depends_on" and relation["certainty"] == "stated"
    assert (await relate(client, headers, atlas, db, "depends_on"))["id"] == relation["id"]  # idempotent

    self_edge = await client.post(
        "/api/v1/knowledge/relations",
        json={"source_entity_id": atlas["id"], "target_entity_id": atlas["id"], "relation_type": "uses"},
        headers=headers,
    )
    assert self_edge.status_code == 422
    bad_type = await client.post(
        "/api/v1/knowledge/relations",
        json={"source_entity_id": atlas["id"], "target_entity_id": db["id"], "relation_type": "drop; table"},
        headers=headers,
    )
    assert bad_type.status_code == 422
    detail = (await client.get(f"/api/v1/knowledge/relations/{relation['id']}", headers=headers)).json()
    assert detail["sources"][0]["source_type"] == "manual"

    archived = await client.patch(
        f"/api/v1/knowledge/relations/{relation['id']}", json={"status": "archived"}, headers=headers
    )
    assert archived.json()["status"] == "archived"
    graph = (await client.get(f"/api/v1/knowledge/graph?center_id={atlas['id']}", headers=headers)).json()
    assert graph["edges"] == [] and [n["id"] for n in graph["nodes"]] == [atlas["id"]]
    assert (await client.delete(f"/api/v1/knowledge/relations/{relation['id']}", headers=headers)).status_code == 204
    assert (await client.delete(f"/api/v1/knowledge/relations/{relation['id']}", headers=headers)).status_code == 404


async def test_traversal_is_bounded_by_depth_and_node_limit(client):
    headers = await register_and_login(client, "kg_traverse")
    chain = [await entity(client, headers, f"Node {name}") for name in "ABCDE"]
    for left, right in zip(chain, chain[1:]):
        await relate(client, headers, left, right, "leads_to")

    def ids(graph):
        return sorted(n["id"] for n in graph["nodes"])

    one = (await client.get(f"/api/v1/knowledge/graph?center_id={chain[0]['id']}&depth=1", headers=headers)).json()
    assert ids(one) == sorted(n["id"] for n in chain[:2])
    three = (await client.get(f"/api/v1/knowledge/graph?center_id={chain[0]['id']}&depth=3", headers=headers)).json()
    assert ids(three) == sorted(n["id"] for n in chain[:4])
    assert {n["id"]: n["hops"] for n in three["nodes"]}[chain[3]["id"]] == 3
    assert len(three["edges"]) == 3
    capped = (await client.get(
        f"/api/v1/knowledge/graph?center_id={chain[2]['id']}&depth=3&limit=3", headers=headers
    )).json()
    assert len(capped["nodes"]) == 3 and capped["truncated"] is True
    typed = (await client.get(
        f"/api/v1/knowledge/graph?center_id={chain[0]['id']}&depth=3&relation_type=nothing", headers=headers
    )).json()
    assert ids(typed) == [chain[0]["id"]]
    assert (await client.get("/api/v1/knowledge/graph?center_id=99999999", headers=headers)).status_code == 404
    overview = (await client.get("/api/v1/knowledge/graph", headers=headers)).json()
    assert len(overview["nodes"]) == 5 and len(overview["edges"]) == 4

    path = (await client.get(
        f"/api/v1/knowledge/path?from_id={chain[0]['id']}&to_id={chain[3]['id']}&max_depth=3", headers=headers
    )).json()
    assert path["found"] and [n["id"] for n in path["nodes"]] == [n["id"] for n in chain[:4]]
    assert len(path["edges"]) == 3
    # Shorter than the real distance, or beyond the configured ceiling (graph_max_depth=3): not found.
    for to, depth in ((chain[3], 2), (chain[4], 6)):
        miss = (await client.get(
            f"/api/v1/knowledge/path?from_id={chain[0]['id']}&to_id={to['id']}&max_depth={depth}", headers=headers
        )).json()
        assert miss["found"] is False
    island = await entity(client, headers, "Island")
    none = (await client.get(
        f"/api/v1/knowledge/path?from_id={chain[0]['id']}&to_id={island['id']}", headers=headers
    )).json()
    assert none["found"] is False


async def test_relationships_never_leak_between_projects(client):
    headers = await register_and_login(client, "kg_projects")
    ws, p1 = await make_project(client, headers, name="alpha")
    _, p2 = await make_project(client, headers, workspace_id=ws, name="beta")
    shared = await entity(client, headers, "Shared concept")  # user-wide
    a = await entity(client, headers, "Alpha secret", project_id=p1)
    b = await entity(client, headers, "Beta secret", project_id=p2)

    cross = await client.post(
        "/api/v1/knowledge/relations",
        json={"source_entity_id": a["id"], "target_entity_id": b["id"], "relation_type": "knows"},
        headers=headers,
    )
    assert cross.status_code == 422
    await relate(client, headers, a, shared, "uses")
    await relate(client, headers, b, shared, "uses")

    in_alpha = (await client.get(
        f"/api/v1/knowledge/graph?center_id={shared['id']}&depth=2&project_id={p1}", headers=headers
    )).json()
    assert sorted(n["name"] for n in in_alpha["nodes"]) == ["Alpha secret", "Shared concept"]
    in_beta = (await client.get(
        f"/api/v1/knowledge/graph?center_id={shared['id']}&depth=2&project_id={p2}", headers=headers
    )).json()
    assert sorted(n["name"] for n in in_beta["nodes"]) == ["Beta secret", "Shared concept"]
    # A path from alpha to beta through the shared node is invisible inside one project.
    scoped = (await client.get(
        f"/api/v1/knowledge/path?from_id={a['id']}&to_id={b['id']}&project_id={p1}", headers=headers
    )).json()
    assert scoped["found"] is False
    # Entities of a project the caller is not in cannot be created.
    stranger = await register_and_login(client, "kg_projects_stranger")
    denied = await client.post(
        "/api/v1/knowledge/entities", json={"name": "Intruder", "project_id": p1}, headers=stranger
    )
    assert denied.status_code == 404


async def test_graph_is_private_per_user(client):
    alice = await register_and_login(client, "kg_alice")
    bob = await register_and_login(client, "kg_bob")
    a1, a2 = await entity(client, alice, "Alice Entity"), await entity(client, alice, "Alice Other")
    rel = await relate(client, alice, a1, a2)
    b1 = await entity(client, bob, "Bob Entity")

    assert (await client.get("/api/v1/knowledge/entities", headers=bob)).json()[0]["id"] == b1["id"]
    assert (await client.get(f"/api/v1/knowledge/entities/{a1['id']}", headers=bob)).status_code == 404
    assert (await client.patch(f"/api/v1/knowledge/entities/{a1['id']}", json={"name": "Hacked"}, headers=bob)).status_code == 404
    assert (await client.delete(f"/api/v1/knowledge/entities/{a1['id']}", headers=bob)).status_code == 404
    assert (await client.get(f"/api/v1/knowledge/relations/{rel['id']}", headers=bob)).status_code == 404
    assert (await client.get(f"/api/v1/knowledge/graph?center_id={a1['id']}", headers=bob)).status_code == 404
    # Bob cannot connect his entity to Alice's, nor probe a path.
    link = await client.post(
        "/api/v1/knowledge/relations",
        json={"source_entity_id": b1["id"], "target_entity_id": a1["id"], "relation_type": "knows"},
        headers=bob,
    )
    assert link.status_code == 404
    probe = await client.get(f"/api/v1/knowledge/path?from_id={b1['id']}&to_id={a1['id']}", headers=bob)
    assert probe.status_code == 404


async def test_entity_edit_archive_and_delete(client):
    headers = await register_and_login(client, "kg_edit")
    one, two = await entity(client, headers, "Original", "concept"), await entity(client, headers, "Taken", "concept")
    renamed = await client.patch(
        f"/api/v1/knowledge/entities/{one['id']}",
        json={"name": "Renamed", "type": "technology", "certainty": "uncertain"}, headers=headers,
    )
    assert renamed.json()["name"] == "Renamed" and renamed.json()["certainty"] == "uncertain"
    assert renamed.json()["confidence"] <= 0.5
    clash = await client.patch(f"/api/v1/knowledge/entities/{two['id']}", json={"name": "renamed", "type": "technology"}, headers=headers)
    assert clash.status_code == 409
    await client.patch(f"/api/v1/knowledge/entities/{two['id']}", json={"status": "archived"}, headers=headers)
    assert [e["name"] for e in (await client.get("/api/v1/knowledge/entities", headers=headers)).json()] == ["Renamed"]
    assert len((await client.get("/api/v1/knowledge/entities?status=all", headers=headers)).json()) == 2
    assert [e["name"] for e in (await client.get("/api/v1/knowledge/entities?q=rename", headers=headers)).json()] == ["Renamed"]
    assert (await client.delete(f"/api/v1/knowledge/entities/{one['id']}", headers=headers)).status_code == 204
    assert (await client.get(f"/api/v1/knowledge/entities/{one['id']}", headers=headers)).status_code == 404


async def test_relationship_based_retrieval_finds_memories_through_the_graph(client, db_session):
    headers = await register_and_login(client, "kg_retrieval")
    uid = await user_id_of(client, headers)
    service = MemoryService(db_session)
    atlas = await entity(client, headers, "Atlas", "project")
    billing = await entity(client, headers, "Billing", "project")
    await relate(client, headers, atlas, billing, "depends_on")

    # Neither memory shares a word with the query: only the graph can find them
    # (no embedding provider in this test, so retrieval is lexical + graph).
    linked, _ = await service.save(uid, "Release freezes start on the 20th", entity_ids=[atlas["id"]])
    neighbour, _ = await service.save(uid, "Invoices are rounded to cents", entity_ids=[billing["id"]])
    await service.save(uid, "Unrelated hiking trip")

    hits = await service.search(uid, "Tell me about Atlas", limit=5)
    by_content = {h.memory.content: h for h in hits}
    assert set(by_content) == {linked.content, neighbour.content}
    assert by_content[linked.content].match == "graph" and by_content[linked.content].graph_hops == 0
    assert by_content[neighbour.content].graph_hops == 1  # one relationship away
    assert by_content[linked.content].relevance > by_content[neighbour.content].relevance
    assert await service.search(uid, "Tell me about Atlas", limit=5, include_graph=False) == []

    detail = (await client.get(f"/api/v1/knowledge/entities/{atlas['id']}", headers=headers)).json()
    assert [m["content"] for m in detail["memories"]] == [linked.content]
    assert [n["name"] for n in detail["neighbours"]] == ["Billing"]
    mem_detail = (await client.get(f"/api/v1/memories/{linked.id}", headers=headers)).json()
    assert [e["name"] for e in mem_detail["entities"]] == ["Atlas"]


async def test_entity_limit_is_enforced(client, monkeypatch):
    from app.core.config import get_settings

    headers = await register_and_login(client, "kg_limit")
    monkeypatch.setattr(get_settings(), "max_entities_per_user", 2)
    await entity(client, headers, "One entity")
    await entity(client, headers, "Two entity")
    over = await client.post("/api/v1/knowledge/entities", json={"name": "Three entity"}, headers=headers)
    assert over.status_code == 409
    again = await client.post("/api/v1/knowledge/entities", json={"name": "one entity"}, headers=headers)
    assert again.status_code == 201  # an existing entity is not "new"


@pytest.mark.parametrize("param", ["from_id=0&to_id=1", "from_id=1&to_id=99999999999", "from_id=1"])
async def test_path_parameters_are_validated(client, param):
    headers = await register_and_login(client, "kg_params")
    assert (await client.get(f"/api/v1/knowledge/path?{param}", headers=headers)).status_code == 422

"""Memory intelligence: learning from finished work, consolidation, and
the background jobs that run them."""
import json

import pytest
from sqlalchemy import select

from app.clients.embedding_client import EmbeddingClient
from app.clients.llm.base import LLMUsage
from app.domain.code.models import CodeProject
from app.domain.knowledge.models import KgEntity, KgRelation
from app.domain.memory.models import EMBEDDING_DIMENSIONS, Memory, MemorySource
from app.domain.research.models import ResearchClaim, ResearchSession, ResearchSource
from app.domain.workflows.models import WorkflowRun
from app.domain.workspaces.models import Project
from app.memory.extraction import MemoryExtractor, parse_extraction
from app.repositories.job_repository import JobRepository
from app.repositories.user_repository import UserRepository
from app.services.memory_intelligence_service import MemoryIntelligenceService
from app.services.memory_service import MemoryService
from app.workers.job_handlers import memory_jobs
from app.workers.jobs import run_job
from tests.platform_helpers import register_and_login, user_id_of


class ScriptedClient:
    """An LLMClient that returns a fixed reply (no provider is ever called)."""

    def __init__(self, reply: str):
        self.reply, self.calls = reply, []

    async def complete(self, messages, temperature=None, model=None, max_tokens=None):
        self.calls.append(messages[0]["content"])
        return self.reply, LLMUsage(10, 10, 20)


def payload(**overrides) -> str:
    data = {
        "entities": [
            {"name": "Atlas", "type": "project", "description": "internal platform"},
            {"name": "PostgreSQL", "type": "technology"},
        ],
        "memories": [
            {"content": "Atlas stores its data in PostgreSQL 16.", "kind": "decision",
             "certainty": "stated", "confidence": 0.9, "entities": ["Atlas", "PostgreSQL"]},
            {"content": "Atlas may need sharding next year.", "kind": "fact",
             "certainty": "uncertain", "confidence": 0.9, "entities": ["Atlas"]},
        ],
        "relations": [{"source": "Atlas", "target": "PostgreSQL", "type": "depends_on"}],
    }
    data.update(overrides)
    return json.dumps(data)


def extractor(reply: str) -> MemoryExtractor:
    return MemoryExtractor(ScriptedClient(reply))


async def make_user(session, name):
    return (await UserRepository(session).create(name, "hash")).id


async def goal_run(session, user_id, *, output="We chose PostgreSQL for Atlas.", project_id=None, status="completed"):
    run = WorkflowRun(
        user_id=user_id, trigger="goal", status=status, input="Pick a database", goal="Pick a database for Atlas",
        output=output, project_id=project_id, definition={"steps": []},
    )
    session.add(run)
    await session.flush()
    return run


async def test_goal_run_is_learned_with_provenance_and_epistemic_guard(db_session):
    uid = await make_user(db_session, "ing_goal")
    run = await goal_run(db_session, uid)
    service = MemoryIntelligenceService(db_session, extractor=extractor(payload()))

    result = await service.ingest_goal_run(uid, run.id)
    assert (result.memories_created, result.entities_created, result.relations_created) == (2, 2, 1)

    memories = {m.content: m for m in (await db_session.execute(select(Memory).where(Memory.user_id == uid))).scalars()}
    decision = memories["Atlas stores its data in PostgreSQL 16."]
    assert (decision.kind, decision.certainty, decision.source, decision.scope) == ("decision", "stated", "agent", "user")
    unsure = memories["Atlas may need sharding next year."]
    # Claimed as a fact by the model, but uncertain: stored as an unconfirmed note.
    assert (unsure.kind, unsure.certainty, unsure.confidence) == ("note", "uncertain", 0.5)

    sources = (await db_session.execute(select(MemorySource).where(MemorySource.user_id == uid))).scalars().all()
    assert {(s.source_type, s.source_id) for s in sources} == {("goal_run", run.id)}
    entity_names = {e.name for e in (await db_session.execute(select(KgEntity).where(KgEntity.user_id == uid))).scalars()}
    assert entity_names == {"Atlas", "PostgreSQL"}
    relation = (await db_session.execute(select(KgRelation).where(KgRelation.user_id == uid))).scalar_one()
    assert (relation.relation_type, relation.certainty) == ("depends_on", "inferred")

    # Idempotent: the same run is not learned twice.
    again = await service.ingest_goal_run(uid, run.id)
    assert again.skipped and again.memories_created == 0


async def test_ingestion_refuses_other_users_and_unfinished_work(db_session):
    owner, other = await make_user(db_session, "ing_owner"), await make_user(db_session, "ing_other")
    done = await goal_run(db_session, owner)
    running = await goal_run(db_session, owner, status="running", output=None)
    service = MemoryIntelligenceService(db_session, extractor=extractor(payload()))
    from app.core.exceptions import NotFoundError

    with pytest.raises(NotFoundError):
        await service.ingest_goal_run(other, done.id)
    with pytest.raises(NotFoundError):
        await service.assert_source_owned(other, "goal_run", done.id)
    assert (await service.ingest_goal_run(owner, running.id)).skipped
    assert (await db_session.execute(select(Memory).where(Memory.user_id == other))).first() is None


async def test_the_same_knowledge_from_two_runs_is_merged_not_duplicated(db_session, monkeypatch):
    async def embed(self, text):
        vector = [0.0] * EMBEDDING_DIMENSIONS
        vector[0] = 1.0  # every text is "the same topic": paraphrases are close
        return vector

    monkeypatch.setattr(EmbeddingClient, "embed", embed)
    uid = await make_user(db_session, "ing_merge")
    first, second = await goal_run(db_session, uid), await goal_run(db_session, uid)
    service = MemoryIntelligenceService(db_session, extractor=extractor(payload()))
    await service.ingest_goal_run(uid, first.id)
    paraphrase = payload(memories=[
        {"content": "The Atlas stores its data in the PostgreSQL 16!", "kind": "decision",
         "certainty": "stated", "entities": ["Atlas"]},
        {"content": "Atlas stores its data in PostgreSQL 15.", "kind": "decision", "certainty": "stated"},
    ])
    service = MemoryIntelligenceService(db_session, extractor=extractor(paraphrase))
    result = await service.ingest_goal_run(uid, second.id)

    assert result.memories_merged == 1  # the paraphrase became provenance on the original
    contents = [m.content for m in (await db_session.execute(select(Memory).where(Memory.user_id == uid))).scalars()]
    assert len(contents) == 3  # 2 from the first run + the genuinely different "15" memory
    original = (await db_session.execute(
        select(Memory).where(Memory.content == "Atlas stores its data in PostgreSQL 16.")
    )).scalar_one()
    kinds = sorted(
        s.source_id for s in (await db_session.execute(select(MemorySource).where(MemorySource.memory_id == original.id))).scalars()
    )
    assert kinds == sorted([first.id, second.id])
    # PostgreSQL 15 vs 16 is flagged as a possible contradiction, not silently merged.
    from app.repositories.memory_meta_repository import MemoryMetaRepository

    conflicts = await MemoryMetaRepository(db_session).list_conflicts(uid)
    assert len(conflicts) == 1 and "values" in conflicts[0].reason


async def test_research_claims_keep_their_citations_and_unsupported_ones_are_not_remembered(db_session):
    uid = await make_user(db_session, "ing_research")
    research = ResearchSession(
        owner_id=uid, title="Battery chemistry", question="What is new?", report_status="ready",
        report_markdown="# Report\nSodium-ion cells are cheaper.",
    )
    db_session.add(research)
    await db_session.flush()
    source = ResearchSource(
        research_id=research.id, owner_id=uid, url="https://example.org/a", canonical_url="https://example.org/a",
        url_hash="a" * 64, domain="example.org", title="Example",
    )
    db_session.add(source)
    await db_session.flush()
    for text, status in (
        ("Sodium-ion cells cost less than lithium-ion cells.", "verified"),
        ("Solid-state cells reach mass market in 2027.", "single_source"),
        ("Graphene batteries are already common.", "unsupported"),
        ("Cobalt prices fell 90 percent.", "contradicted"),
    ):
        db_session.add(ResearchClaim(
            research_id=research.id, owner_id=uid, claim_text=text, kind="fact", status=status,
            supporting=[{"source_id": source.id, "quote": "cells are cheaper"}],
        ))
    await db_session.flush()
    graph = payload(
        entities=[{"name": "Sodium-ion", "type": "technology"}, {"name": "Lithium-ion", "type": "technology"}],
        memories=[{"content": "This must be ignored for research.", "certainty": "stated"}],
        relations=[{"source": "Sodium-ion", "target": "Lithium-ion", "type": "competes_with"}],
    )
    service = MemoryIntelligenceService(db_session, extractor=extractor(graph))
    result = await service.ingest_research(uid, research.id)
    assert result.memories_created == 2

    rows = {m.content: m for m in (await db_session.execute(select(Memory).where(Memory.user_id == uid))).scalars()}
    assert set(rows) == {
        "Sodium-ion cells cost less than lithium-ion cells.", "Solid-state cells reach mass market in 2027.",
    }
    verified = rows["Sodium-ion cells cost less than lithium-ion cells."]
    single = rows["Solid-state cells reach mass market in 2027."]
    assert (verified.kind, verified.certainty, verified.tier) == ("fact", "stated", "semantic")
    assert (single.kind, single.certainty) == ("note", "inferred")  # one source is not a fact
    cite = (await db_session.execute(select(MemorySource).where(MemorySource.memory_id == verified.id))).scalar_one()
    assert (cite.source_type, cite.source_id, cite.source_ref, cite.excerpt) == (
        "research", research.id, "https://example.org/a", "cells are cheaper",
    )
    names = {e.name: e.type for e in (await db_session.execute(select(KgEntity).where(KgEntity.user_id == uid))).scalars()}
    assert names == {"Sodium-ion": "technology", "Lithium-ion": "technology", "Battery chemistry": "document"}
    # The claim is linked to every known entity its text mentions.
    from app.repositories.knowledge_repository import KnowledgeRepository

    linked = await KnowledgeRepository(db_session).entities_of_memory(verified.id, uid)
    assert sorted(e.name for e in linked) == ["Lithium-ion", "Sodium-ion"]
    assert (await service.ingest_research(uid, research.id)).skipped


async def test_repository_joins_the_graph_deterministically(db_session):
    uid = await make_user(db_session, "ing_code")
    from app.domain.workspaces.models import Workspace

    workspace = Workspace(owner_id=uid, name="w")
    db_session.add(workspace)
    await db_session.flush()
    project = Project(workspace_id=workspace.id, owner_id=uid, name="Atlas", description="platform")
    db_session.add(project)
    await db_session.flush()
    code = CodeProject(
        owner_id=uid, project_id=project.id, name="atlas", host="git.example.org", repo_path="team/atlas",
        default_branch="main",
    )
    db_session.add(code)
    await db_session.flush()
    service = MemoryIntelligenceService(db_session)  # no model needed
    result = await service.ingest_code_project(uid, code.id)
    assert (result.entities_created, result.relations_created) == (2, 1)
    relation = (await db_session.execute(select(KgRelation).where(KgRelation.user_id == uid))).scalar_one()
    assert relation.relation_type == "has_repository" and relation.certainty == "stated"
    types = {e.name: e.type for e in (await db_session.execute(select(KgEntity).where(KgEntity.user_id == uid))).scalars()}
    assert types == {"git.example.org/team/atlas": "repository", "Atlas": "project"}
    # Re-running neither duplicates nor fails.
    again = await service.ingest_code_project(uid, code.id)
    assert (again.entities_created, again.relations_created) == (0, 0)


async def test_consolidation_merges_duplicates_keeps_history_and_is_idempotent(db_session, monkeypatch):
    async def embed(self, text):
        vector = [0.0] * EMBEDDING_DIMENSIONS
        vector[1] = 1.0
        return vector

    monkeypatch.setattr(EmbeddingClient, "embed", embed)
    uid = await make_user(db_session, "cons_user")
    memories = MemoryService(db_session)
    # User-typed saves only dedupe exact text, so paraphrases coexist until consolidation.
    weak, _ = await memories.save(uid, "The user prefers dark mode in editors", certainty="inferred")
    strong, _ = await memories.save(uid, "Prefers dark mode in editors", certainty="stated")
    await memories.save(uid, "Lives in Samarkand")

    service = MemoryIntelligenceService(db_session)
    report = await service.consolidate(uid)
    assert report.duplicates_merged == 1
    await db_session.refresh(weak)
    await db_session.refresh(strong)
    assert (strong.status, weak.status, weak.superseded_by_id) == ("active", "superseded", strong.id)
    from app.repositories.memory_meta_repository import MemoryMetaRepository

    versions = await MemoryMetaRepository(db_session).list_versions(weak.id, uid)
    assert versions and versions[0].change_reason == "merged duplicate"
    assert (await service.consolidate(uid)).duplicates_merged == 0


async def test_memories_saved_without_embeddings_are_recovered_later(db_session, monkeypatch):
    uid = await make_user(db_session, "cons_embed")
    memories = MemoryService(db_session)
    memory, _ = await memories.save(uid, "Saved while the provider was down")
    assert memory.embedding is None

    async def embed(self, text):
        return [0.5] * EMBEDDING_DIMENSIONS

    monkeypatch.setattr(EmbeddingClient, "embed", embed)
    report = await MemoryIntelligenceService(db_session).consolidate(uid)
    assert report.re_embedded == 1 and memory.embedding is not None and memory.embedding_model


async def test_stale_memories_are_listed_but_preferences_never_go_stale(db_session):
    from datetime import datetime, timedelta, timezone

    uid = await make_user(db_session, "cons_stale")
    memories = MemoryService(db_session)
    old_note, _ = await memories.save(uid, "An old episode note", tier="episodic")
    pref, _ = await memories.save(uid, "Prefers tabs", kind="preference", tier="episodic")
    fresh, _ = await memories.save(uid, "A fresh note", tier="episodic")
    for memory in (old_note, pref):
        memory.updated_at = datetime.now(timezone.utc) - timedelta(days=400)
    await db_session.flush()
    from app.repositories.memory_repository import MemoryRepository

    stale = await MemoryRepository(db_session).list_stale(uid, limit=10)
    assert [m.id for m in stale] == [old_note.id] and fresh.id not in [m.id for m in stale]


# --- background jobs -------------------------------------------------------


@pytest.fixture
def fake_llm(monkeypatch):
    holder = {"reply": payload()}
    monkeypatch.setattr(memory_jobs, "build_extractor", lambda settings: extractor(holder["reply"]))
    return holder


async def test_ingest_job_learns_from_a_run_and_is_safe_to_repeat(independent_session_client, independent_session, fake_llm):
    client = independent_session_client
    headers = await register_and_login(client, "job_ingest")
    uid = await user_id_of(client, headers)
    run = await goal_run(independent_session, uid)
    await independent_session.commit()

    accepted = await client.post(
        "/api/v1/memories/ingest", json={"source_type": "goal_run", "source_id": run.id}, headers=headers
    )
    assert accepted.status_code == 202
    assert await run_job(accepted.json()["job_id"]) == "completed"
    contents = [m["content"] for m in (await client.get("/api/v1/memories", headers=headers)).json()]
    assert sorted(contents) == ["Atlas may need sharding next year.", "Atlas stores its data in PostgreSQL 16."]
    assert (await client.get("/api/v1/memories/overview", headers=headers)).json()["entities"] == 2

    again = await client.post(
        "/api/v1/memories/ingest", json={"source_type": "goal_run", "source_id": run.id}, headers=headers
    )
    assert await run_job(again.json()["job_id"]) == "completed"
    assert len((await client.get("/api/v1/memories", headers=headers)).json()) == 2


async def test_automatic_ingestion_respects_the_users_switch(independent_session_client, independent_session, fake_llm):
    client = independent_session_client
    headers = await register_and_login(client, "job_switch")
    uid = await user_id_of(client, headers)
    run = await goal_run(independent_session, uid)
    await client.put("/api/v1/memories/settings", json={"auto_extract": False}, headers=headers)
    job = await JobRepository(independent_session).enqueue(
        "memory_ingest", {"source_type": "goal_run", "source_id": run.id}, uid
    )
    await independent_session.commit()
    assert await run_job(job.id) == "completed"
    assert (await client.get("/api/v1/memories", headers=headers)).json() == []
    # An explicit request from the Memory page still works while auto-extract is off.
    explicit = await client.post(
        "/api/v1/memories/ingest", json={"source_type": "goal_run", "source_id": run.id}, headers=headers
    )
    assert await run_job(explicit.json()["job_id"]) == "completed"
    assert len((await client.get("/api/v1/memories", headers=headers)).json()) == 2
    # Turning memory off stops even explicit ingestion.
    await client.delete("/api/v1/memories?confirm=true", headers=headers)
    await client.put("/api/v1/memories/settings", json={"enabled": False}, headers=headers)
    off = await client.post(
        "/api/v1/memories/ingest", json={"source_type": "goal_run", "source_id": run.id}, headers=headers
    )
    assert await run_job(off.json()["job_id"]) == "completed"
    assert (await client.get("/api/v1/memories?status=all", headers=headers)).json() == []


async def test_unparseable_model_output_leaves_nothing_behind(independent_session_client, independent_session, fake_llm):
    client = independent_session_client
    headers = await register_and_login(client, "job_garbage")
    uid = await user_id_of(client, headers)
    run = await goal_run(independent_session, uid)
    await independent_session.commit()
    fake_llm["reply"] = "Sorry, I cannot do that."
    job = await client.post(
        "/api/v1/memories/ingest", json={"source_type": "goal_run", "source_id": run.id}, headers=headers
    )
    assert await run_job(job.json()["job_id"]) == "completed"
    assert (await client.get("/api/v1/memories?status=all", headers=headers)).json() == []
    assert (await client.get("/api/v1/memories/overview", headers=headers)).json()["entities"] == 0


async def test_consolidate_job_archives_expired_memories(independent_session_client):
    client = independent_session_client
    headers = await register_and_login(client, "job_consolidate")
    created = (await client.post(
        "/api/v1/memories", json={"content": "Short lived context", "tier": "short_term"}, headers=headers
    )).json()
    await client.patch(
        f"/api/v1/memories/{created['id']}", json={"expires_at": "2020-01-01T00:00:00Z"}, headers=headers
    )
    job = await client.post("/api/v1/memories/consolidate", headers=headers)
    assert job.status_code == 202
    assert await run_job(job.json()["job_id"]) == "completed"
    archived = (await client.get("/api/v1/memories?status=archived", headers=headers)).json()
    assert [m["id"] for m in archived] == [created["id"]]


def test_parse_is_the_only_gate_for_model_output():
    assert parse_extraction(payload(), 5).memories[1].kind == "note"

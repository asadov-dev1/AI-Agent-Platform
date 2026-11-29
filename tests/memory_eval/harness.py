"""Runs the synthetic dataset through the real MemoryService against the
test PostgreSQL database and computes retrieval-quality metrics.

Retrieval goes through ``MemoryService.recall_for_prompt`` -- the call the
chat worker makes before every reply -- so scope resolution, permission
checks, filtering, fusion and post-processing are all measured, not a
re-implementation of them."""
import math
import statistics
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from app.domain.memory.models import Memory
from app.repositories.memory_repository import MemoryRepository
from app.services.memory_service import (
    MemoryService,
    content_hash,
    format_memories_for_prompt,
)
from tests.memory_eval.dataset import (
    QUERIES,
    SEEDS,
    U1_FORBIDDEN_ALWAYS,
    noise_memories,
)
from tests.memory_eval.embedder import embed_text
from tests.platform_helpers import register_and_login, user_id_of

STALE_REASONS = {"expired", "archived", "deleted"}
SCOPE_REASONS = {"other_project", "other_workspace", "out_of_scope", "other_agent"}


async def build_world(client, session, *, noise_per_user: int = 300) -> dict:
    users, headers = {}, {}
    for name in ("u1", "u2", "u3"):
        headers[name] = await register_and_login(client, f"memeval_{name}")
        users[name] = await user_id_of(client, headers[name])

    async def workspace(owner, name):
        r = await client.post("/api/v1/workspaces", json={"name": name}, headers=headers[owner])
        assert r.status_code == 201, r.text
        return r.json()["id"]

    async def project(owner, ws, name):
        r = await client.post(f"/api/v1/projects?workspace_id={ws}", json={"name": name}, headers=headers[owner])
        assert r.status_code == 201, r.text
        return r.json()["id"]

    w1, w2 = await workspace("u1", "Orbit"), await workspace("u1", "Nebula")
    projects = {"P1": await project("u1", w1, "Atlas"), "P1b": await project("u1", w1, "Beacon"),
                "P2": await project("u1", w2, "Comet")}
    workspaces = {"W1": w1, "W2": w2}
    r = await client.post(f"/api/v1/workspaces/{w1}/members", json={"user_id": users["u3"]}, headers=headers["u1"])
    assert r.status_code == 201, r.text

    service = MemoryService(session)
    keys: dict[str, int] = {}
    for seed in SEEDS:
        uid = users[seed.user]
        if seed.op == "save":
            kw = dict(seed.kw)
            if "project" in kw:
                kw["project_id"] = projects[kw.pop("project")]
            if "workspace" in kw:
                kw["workspace_id"] = workspaces[kw.pop("workspace")]
            memory, _ = await service.save(uid, seed.content, **kw)
            keys[seed.key] = memory.id
        elif seed.op == "update":
            await service.update(uid, keys[seed.key], content=seed.content)
        elif seed.op == "archive":
            await service.set_archived(uid, keys[seed.key], True)
        elif seed.op == "expire":
            await session.execute(
                update(Memory).where(Memory.id == keys[seed.key])
                .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
            )
        elif seed.op == "delete":
            assert await MemoryRepository(session).delete_owned(keys[seed.key], uid)
        else:  # pragma: no cover
            raise AssertionError(seed.op)
    # Background notes, inserted directly (bulk) with embeddings.
    repo = MemoryRepository(session)
    for name in ("u1", "u2"):
        for text in (noise_memories(noise_per_user, seed=1729 if name == "u1" else 1730)):
            await repo.add(
                user_id=users[name], scope="user", tier="long_term", kind="note", source="agent",
                certainty="inferred", confidence=0.8, content=text, content_hash=content_hash(text),
                embedding=embed_text(text), embedding_model="eval", version=1, status="active",
                updated_at=datetime.now(UTC),
            )
    await session.commit()
    return {"users": users, "headers": headers, "projects": projects, "workspaces": workspaces,
            "keys": keys, "service": service}


def _dcg(gains: list[int]) -> float:
    return sum(g / math.log2(i + 2) for i, g in enumerate(gains))


async def evaluate(world, *, k: int = 5) -> dict:
    service: MemoryService = world["service"]
    id_to_key = {v: k_ for k_, v in world["keys"].items()}
    rows, latencies = [], []
    forbidden_counts: dict[str, int] = {}
    totals = {"hits": 0, "duplicates": 0, "foreign_owner": 0, "prompt_chars": 0}
    recalls, precisions, mrrs, ndcgs, empty_query_hits = [], [], [], [], []
    for q in QUERIES:
        uid = world["users"][q.user]
        project_id = world["projects"][q.project] if q.project else None
        started = time.perf_counter()
        hits = await service.recall_for_prompt(uid, q.text, project_id, q.agent_id)
        latencies.append((time.perf_counter() - started) * 1000)
        hits = hits[:k]
        returned = [id_to_key.get(h.memory.id, "noise") for h in hits]
        totals["hits"] += len(hits)
        totals["prompt_chars"] += len(format_memories_for_prompt(hits)) if hits else 0
        totals["foreign_owner"] += sum(1 for h in hits if h.memory.user_id != uid)
        forbidden = dict(q.forbidden)
        if q.user == "u1":
            forbidden = {**U1_FORBIDDEN_ALWAYS, **forbidden}
        for key in returned:
            if key in forbidden:
                forbidden_counts[forbidden[key]] = forbidden_counts.get(forbidden[key], 0) + 1
        group_of = {key: gi for gi, group in enumerate(q.relevant) for key in group}
        seen_groups, gains, useful, dupes, first_rank = set(), [], 0, 0, None
        for rank, key in enumerate(returned):
            gi = group_of.get(key)
            if gi is None:
                gains.append(0)
            elif gi in seen_groups:
                gains.append(0)
                dupes += 1
            else:
                seen_groups.add(gi)
                gains.append(1)
                useful += 1
                first_rank = rank if first_rank is None else first_rank
        totals["duplicates"] += dupes
        if q.relevant:
            recalls.append(len(seen_groups) / len(q.relevant))
            precisions.append(useful / len(returned) if returned else 0.0)
            mrrs.append(1.0 / (first_rank + 1) if first_rank is not None else 0.0)
            ideal = _dcg([1] * min(len(q.relevant), k))
            ndcgs.append(_dcg(gains) / ideal if ideal else 0.0)
        else:
            empty_query_hits.append(len(returned))
        rows.append({
            "qid": q.qid, "category": q.category, "returned": returned,
            "noise": [h.memory.content for h in hits if h.memory.id not in id_to_key],
            "matched_by": [list(h.matched_by) for h in hits],
        })
    latencies.sort()
    def p(pct):
        return round(latencies[min(len(latencies) - 1, round(pct / 100 * (len(latencies) - 1)))], 2)
    stale = sum(v for r, v in forbidden_counts.items() if r in STALE_REASONS)
    return {
        "k": k,
        "queries": len(QUERIES),
        "recall_at_k": round(statistics.mean(recalls), 4),
        "precision_at_k": round(statistics.mean(precisions), 4),
        "mrr": round(statistics.mean(mrrs), 4),
        "ndcg_at_k": round(statistics.mean(ndcgs), 4),
        "duplicate_rate": round(totals["duplicates"] / totals["hits"], 4) if totals["hits"] else 0.0,
        "stale_hits": stale,
        "contradicted_hits": forbidden_counts.get("contradicted", 0),
        "leak_hits": forbidden_counts.get("leak", 0) + totals["foreign_owner"],
        "scope_violation_hits": sum(v for r, v in forbidden_counts.items() if r in SCOPE_REASONS),
        "avg_hits_on_no_answer_queries": round(statistics.mean(empty_query_hits), 3),
        "avg_hits_per_query": round(totals["hits"] / len(QUERIES), 3),
        "avg_prompt_chars": round(totals["prompt_chars"] / len(QUERIES), 1),
        "latency_ms_p50": p(50),
        "latency_ms_p95": p(95),
        "per_query": rows,
    }

"""Memory retrieval evaluation (synthetic dataset, real PostgreSQL).

Set MEMORY_EVAL_OUT=<path> to write the full metrics as JSON. The
assertions are the quality floor the retrieval must keep; the published
baseline/after numbers are in docs/MEMORY_RETRIEVAL_EVALUATION.md."""
import json
import os
from pathlib import Path

import pytest

from app.clients.embedding_client import EmbeddingClient
from tests.memory_eval.embedder import embed_text
from tests.memory_eval.harness import build_world, evaluate


@pytest.fixture
def concept_embeddings(monkeypatch):
    async def embed(self, value):
        return embed_text(value)

    monkeypatch.setattr(EmbeddingClient, "embed", embed)


async def test_memory_retrieval_quality(client, db_session, concept_embeddings):
    world = await build_world(client, db_session)
    metrics = await evaluate(world)
    out = os.environ.get("MEMORY_EVAL_OUT")
    if out:
        Path(out).write_text(json.dumps(metrics, indent=2))
    summary = {k: v for k, v in metrics.items() if k != "per_query"}
    print(json.dumps(summary, indent=2))
    # Hard isolation guarantees: never relaxed.
    assert metrics["leak_hits"] == 0, summary
    assert metrics["scope_violation_hits"] == 0, summary
    assert metrics["stale_hits"] == 0, summary

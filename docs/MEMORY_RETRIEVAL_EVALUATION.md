# Long-Term Memory Retrieval Quality — Evaluation

Checkpoint: *Production-Grade Long-Term Memory Retrieval Quality* (2026-11-29).
Raw metrics: [`memory_eval/baseline.json`](memory_eval/baseline.json),
[`memory_eval/after.json`](memory_eval/after.json).

## What was measured

The retrieval the chat worker runs before every reply
(`MemoryService.recall_for_prompt`, k = `memory_recall_limit` = 5), on the
real test PostgreSQL (pgvector + full-text), with a synthetic dataset:

| Item | Where |
|---|---|
| Dataset (3 invented users, 2 workspaces, 3 projects, 40 seeded memories, 2 × 300 background notes, 32 queries) | `tests/memory_eval/dataset.py` |
| Deterministic embedder (concept dimensions for synonyms, hashed dimensions for other words, shared function-word noise) | `tests/memory_eval/embedder.py` |
| Harness and metric definitions | `tests/memory_eval/harness.py` |
| Runner (asserts zero leaks, scope violations and stale hits) | `tests/memory_eval/test_memory_retrieval_eval.py` |

Reproduce: `. scripts/testenv.sh && MEMORY_EVAL_OUT=/path/out.json .venv/bin/python -m pytest tests/memory_eval -q -s`

No production data and no real personal data are used. Query categories:
semantic paraphrase (7), keyword or identifier (4), duplicate (1),
contradiction (3), update (1), lifecycle (expired, archived, deleted: 3),
scope (project, workspace, agent, no project: 9), cross-account isolation (3),
no-answer (1).

Metric definitions:

- **Recall@5**: share of relevant groups returned. Duplicate copies form one group.
- **Precision@5**: useful hits divided by hits returned. A second copy of a
  group does not count as useful.
- **MRR / nDCG@5**: rank quality with binary gains.
- **Duplicate rate**: redundant hits divided by all hits.
- **Stale / contradicted / leak / scope-violation hits**: forbidden memories
  returned, counted across all queries.
- **Prompt chars**: average size of the injected `<memory>` block per query.

The baseline was taken on unchanged code (commit `94ea6bb`), with the same
dataset and embedder as the after run, and was identical across 3 runs.
The after numbers were also identical across 3 runs; only latency varied.

## Results

| Metric | Baseline | After | Change |
|---|---|---|---|
| Recall@5 | 0.9615 | **1.0000** | +0.04 |
| Precision@5 | 0.4051 | **0.8590** | +112 % |
| MRR | 0.9423 | **1.0000** | +0.06 |
| nDCG@5 | 0.9473 | **1.0000** | +0.05 |
| Duplicate rate | 0.0156 | **0.0** | removed |
| Contradicted hits | 3 | **0** | removed |
| Stale hits (expired, archived, deleted) | 0 | 0 | unchanged (already correct) |
| Cross-user / cross-workspace leak hits | 0 | 0 | unchanged (already correct) |
| Scope-violation hits | 0 | 0 | unchanged |
| Hits on no-answer queries (avg) | 5.0 | **0.67** | −87 % |
| Hits per query (avg) | 4.0 | 1.19 | −70 % |
| Injected prompt size, chars (avg) | 650.5 | **413.9** | −36 % |
| Recall latency p50 / p95, ms | 13.7 / 17.0 | 11.6 / 17.0 | no regression |

Large collection (`test_retrieval_under_a_large_collection`): 1,900 memories
for each of 2 users plus targets. The paraphrase query and the keyword query
both return the correct memory first, and none of the other user's memories
appear. Search median: 21 ms over 5 runs, with the HNSW index path forced.
This test found an index defect. At pgvector's default `ef_search` (40), the
isolated true neighbour was missed. It was fixed by setting `HNSW_EF_SEARCH = 200`
in `app/repositories/memory_repository.py`. At 100 the test still failed 2 of 3
runs; at 200 it passed 8 of 8.

### What changed the numbers

| Cause in baseline | Fix | Code |
|---|---|---|
| Function words ("what", "the", "should", "about") reached the full-text OR-query; the `simple` config has no stopword list, so ordinary notes filled every result | Function words are removed before building the query. tsquery safety is unchanged: tokens are still letters and digits only | `QUERY_STOPWORDS`, `text_query_terms` in `app/repositories/memory_repository.py` |
| No stemming: "deploy" did not match "deploys" | Terms of 5+ characters match as prefixes (`term:*`). Found to be needed in testing: at 4 characters, "work" matched "workshop" | `MemoryRepository.search_text` |
| Long tail of weak hits | Hits below 30 % of the best hit's fused score are dropped | `RELATIVE_FLOOR`, `app/memory/selection.py` |
| Duplicate memories both returned (user saves are not merged by wording) | A near-duplicate of a better-ranked hit is skipped. Overlap ≥ 0.8, with the same polarity and numbers | `select()` in `app/memory/selection.py` |
| Contradicting memories both returned | Only the more trustworthy memory of a contradicting pair is passed on: user-stated beats inferred, then higher confidence, then newer. This applies to recorded open conflicts and to live polarity contradictions. A number-only difference counts only at overlap ≥ 0.75, so "order 1234" vs "order 5678" are two facts. A conflict the user dismissed keeps both. Stored data is never changed | same |

Tried and removed: a gate requiring text-only hits to cover ≥ 34 % of the
query terms. With function words already filtered, it added no precision,
lowered recall (0.96 vs 1.0), and broke a real chat case: a long message
with an attachment in which one word matched the memory. It is not in the
code.

## Remaining limitations (measured, not hidden)

- **The embedder is synthetic.** These numbers measure the ranking,
  filtering and isolation logic. They do not measure the quality of the
  configured embedding model, which was not called. Real-model numbers
  need a run against the provider with a held-out set.
- **Semantic-only weak hits remain.** 4 of the 38 after-run hits are
  background notes matched only by vector similarity just inside the
  0.75 cosine-distance cutoff (`memory_recall_max_distance`). The cutoff was
  not retuned, because tuning it against a synthetic embedder would not
  carry over to the real model.
- **Undetected contradictions.** A contradiction that neither the lexical
  detector nor the user has flagged, for example "lives in Berlin" vs
  "moved to Lisbon" (low word overlap), is not suppressed. Both memories
  are returned, ranked by relevance and freshness.
- **Keyword precision is lexical.** For "Seat preference on long flights?",
  the style memory ("Wants concise answers without long introductions")
  is also returned, through the word "long". This is intended hybrid
  behaviour, and it counts against precision.

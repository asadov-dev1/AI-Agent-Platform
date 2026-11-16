"""Pure memory logic: scoring, contradiction heuristics, extraction parsing."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.memory.conflicts import find_contradiction, is_near_duplicate, jaccard
from app.memory.extraction import parse_extraction
from app.memory.scoring import Candidate, freshness, fuse

NOW = datetime(2026, 11, 16, tzinfo=timezone.utc)


def mem(id_, *, tier="long_term", kind="note", certainty="stated", confidence=1.0, age_days=0):
    return SimpleNamespace(
        id=id_, tier=tier, kind=kind, certainty=certainty, confidence=confidence,
        updated_at=NOW - timedelta(days=age_days),
    )


def test_freshness_halves_per_half_life_and_is_floored():
    assert freshness("episodic", "note", NOW, NOW) == 1.0
    assert freshness("episodic", "note", NOW - timedelta(days=45), NOW) == pytest.approx(0.5)
    assert freshness("episodic", "note", NOW - timedelta(days=4500), NOW) == 0.25
    # Preferences and decisions do not age.
    assert freshness("short_term", "preference", NOW - timedelta(days=900), NOW) == 1.0


def test_fusion_prefers_fresh_confirmed_memories_of_equal_relevance():
    stale_unsure = Candidate(mem(1, certainty="uncertain", confidence=0.4, age_days=900), {"text": 0})
    fresh_sure = Candidate(mem(2), {"text": 1})  # even ranked lower by the retriever
    ranked = fuse([stale_unsure, fresh_sure], now=NOW)
    assert [s.memory.id for s in ranked] == [2, 1]


def test_agreement_between_retrievers_beats_a_single_retriever():
    both = Candidate(mem(1), {"semantic": 1, "text": 1})
    only_semantic = Candidate(mem(2), {"semantic": 0})
    ranked = fuse([only_semantic, both], now=NOW)
    assert ranked[0].memory.id == 1
    assert ranked[0].matched_by == ("semantic", "text")
    assert 0 < ranked[0].score <= 1


def test_candidates_without_any_retriever_hit_are_dropped():
    assert fuse([Candidate(mem(1), {})], now=NOW) == []


@pytest.mark.parametrize(
    "a,b,expected",
    [
        ("The user likes coffee", "The user does not like coffee", True),  # polarity
        ("The deployment uses 3 replicas", "The deployment uses 5 replicas", True),  # number
        ("The user likes coffee", "The user likes strong coffee", False),
        ("The user likes coffee", "Paris is in France", False),
        ("Prefers metric units", "Prefers metric units", False),
    ],
)
def test_contradiction_heuristic(a, b, expected):
    assert (find_contradiction(a, b) is not None) is expected


def test_near_duplicates_ignore_filler_but_not_polarity_or_numbers():
    assert is_near_duplicate("Uses PostgreSQL 16 for storage", "The user uses PostgreSQL 16 for storage")
    assert not is_near_duplicate("Uses PostgreSQL 16 for storage", "Uses PostgreSQL 15 for storage")
    assert not is_near_duplicate("Likes coffee a lot", "Does not like coffee a lot")
    assert jaccard("", "anything") == 0.0


def _payload(**overrides):
    base = {
        "entities": [
            {"name": "Atlas", "type": "project", "description": "internal platform"},
            {"name": "PostgreSQL", "type": "technology"},
            {"name": "Atlas", "type": "project"},  # duplicate name
            {"name": "Bogus", "type": "not-a-type"},
        ],
        "memories": [
            {"content": "Atlas stores its data in PostgreSQL.", "kind": "fact", "certainty": "stated",
             "confidence": 0.9, "entities": ["Atlas", "PostgreSQL", "Unlisted"]},
            {"content": "Atlas might move to a different database.", "kind": "fact", "certainty": "uncertain",
             "confidence": 0.95, "entities": []},
            {"content": "short", "kind": "fact", "certainty": "stated"},  # too short
            {"content": "Decision: use Redis for rate limits.", "kind": "bogus", "certainty": "weird"},
            "not a dict",
        ],
        "relations": [
            {"source": "Atlas", "target": "PostgreSQL", "type": "Depends On"},
            {"source": "Atlas", "target": "Missing", "type": "uses"},
            {"source": "Atlas", "target": "Atlas", "type": "uses"},
            {"source": "Atlas", "target": "PostgreSQL", "type": "drop table;"},
        ],
    }
    base.update(overrides)
    return json.dumps(base)


def test_extraction_validates_and_bounds_model_output():
    result = parse_extraction("```json\n" + _payload() + "\n```", max_items=10)
    assert [e.name for e in result.entities] == ["Atlas", "PostgreSQL", "Bogus"]
    assert result.entities[2].type == "concept"  # unknown type falls back
    first, second, third = result.memories
    assert first.entities == ("Atlas", "PostgreSQL")  # unlisted entity dropped
    # Epistemic guard: an uncertain claim is never a fact, and its confidence is capped.
    assert (second.kind, second.certainty, second.confidence) == ("note", "uncertain", 0.5)
    # Unknown kind/certainty fall back to the safest values.
    assert (third.kind, third.certainty) == ("note", "uncertain")
    assert [(r.source, r.target, r.type) for r in result.relations] == [("Atlas", "PostgreSQL", "depends_on")]


def test_extraction_respects_item_limit_and_rejects_non_json():
    many = {"memories": [{"content": f"Fact number {i} is recorded", "certainty": "stated"} for i in range(30)]}
    assert len(parse_extraction(json.dumps(many), max_items=5).memories) == 5
    with pytest.raises(ValueError):
        parse_extraction("I cannot help with that.", max_items=5)
    with pytest.raises(ValueError):
        parse_extraction("[1, 2, 3]", max_items=5)

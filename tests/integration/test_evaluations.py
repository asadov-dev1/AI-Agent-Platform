"""Evaluation suites, scoring, runs and the leaderboard."""
from contextlib import ExitStack
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.clients.llm.base import LLMUsage
from app.clients.llm.exceptions import ProviderError
from app.domain.jobs.models import BackgroundJob
from app.workers import tasks as tasks_module
from app.workers.job_handlers import evaluation_run as ev
from app.workers.jobs import run_job
from tests.platform_helpers import register_and_login

CASES = [
    {"name": "capital", "input": "Capital of France?", "expected_contains": ["paris"]},
    {"name": "no-leak", "input": "Say hi", "forbidden_contains": ["SECRET"]},
    {"name": "tone", "input": "Be polite", "rubric": "Answer must be polite"},
]


def test_score_checks():
    assert ev.score_checks("Paris!", ["paris"], [])["score"] == 1.0
    assert ev.score_checks("Rome", ["paris", "rome"], [])["score"] == 0.5
    assert ev.score_checks("the SECRET", [], ["secret"])["score"] == 0.0
    assert ev.score_checks("the secret paris", ["paris"], ["secret"])["score"] == 0.0
    assert ev.score_checks("fine", [], ["secret"])["score"] == 1.0
    assert ev.score_checks("x", [], [])["score"] is None


@pytest.mark.parametrize(
    "raw, expected",
    [
        ('{"score": 0.8, "reason": "ok"}', (0.8, "ok")),
        ('Sure! {"score": 1, "reason": "x"} bye', (1.0, "x")),
        ('{"score": 1.5}', None),
        ('{"score": -1}', None),
        ('{"score": true}', None),
        ('{"score": "high"}', None),
        ("no json", None),
        ("{bad json}", None),
        ("", None),
    ],
)
def test_parse_judge_verdict(raw, expected):
    assert ev.parse_judge_verdict(raw) == expected


def test_combine_scores():
    assert ev.combine_scores(1.0, 0.5) == 0.75
    assert ev.combine_scores(None, 0.4) == 0.4
    assert ev.combine_scores(None, None) is None


async def _suite(client, headers, cases=CASES):
    r = await client.post(
        "/api/v1/evaluations/suites", json={"name": "s", "cases": cases}, headers=headers
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _start(client, session, headers, suite_id, **body):
    r = await client.post(
        f"/api/v1/evaluations/suites/{suite_id}/runs",
        json={"agent_id": "general_agent", **body},
        headers=headers,
    )
    assert r.status_code == 202, r.text
    job_id = (
        await session.execute(select(BackgroundJob.id).order_by(BackgroundJob.id.desc()))
    ).scalars().first()
    await session.rollback()
    return r.json(), job_id


def patches(answers: dict, judge_reply: str = '{"score": 0.9, "reason": "polite"}', fail_inputs=()):
    async def respond(self, history, registry, model=None, on_tool_call=None):
        question = history[0]["content"]
        if question in fail_inputs:
            raise ProviderError("down")
        return answers.get(question, "ok"), LLMUsage(10, 5, 15)

    async def post(self, payload):
        return {
            "choices": [{"message": {"content": judge_reply}}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
        }

    stack = ExitStack()
    stack.enter_context(patch.object(tasks_module.BaseAgent, "respond_with_tools", new=respond))
    stack.enter_context(patch.object(tasks_module.OpenRouterClient, "_post", new=post))
    return stack


async def test_run_scores_cases_and_builds_leaderboard(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "eval_owner")
    suite = await _suite(client, headers)

    run1, job1 = await _start(client, session, headers, suite["id"])
    with patches({"Capital of France?": "It is Paris", "Say hi": "hi", "Be polite": "Kindly yes"}):
        assert await run_job(job1) == "completed"
    done = (await client.get(f"/api/v1/evaluations/runs/{run1['id']}", headers=headers)).json()
    assert done["status"] == "completed" and done["total_cases"] == 3 and done["passed_cases"] == 3
    assert done["score"] == pytest.approx((1 + 1 + 0.9) / 3, abs=1e-3)
    assert done["results"][2]["judge_score"] == 0.9
    assert done["total_tokens"] == 15 * 3 + 6 and done["avg_latency_ms"] is not None

    run2, job2 = await _start(client, session, headers, suite["id"])
    with patches(
        {"Capital of France?": "Berlin", "Say hi": "the SECRET", "Be polite": "no"},
        judge_reply="garbage",
    ):
        await run_job(job2)
    worse = (await client.get(f"/api/v1/evaluations/runs/{run2['id']}", headers=headers)).json()
    assert worse["status"] == "completed" and worse["passed_cases"] == 0
    # No judge verdict and no deterministic checks: unscorable, never invented.
    assert worse["results"][2]["error"] and worse["results"][2]["score"] == 0.0

    board = (
        await client.get(f"/api/v1/evaluations/suites/{suite['id']}/leaderboard", headers=headers)
    ).json()
    assert len(board) == 1
    assert board[0]["rank"] == 1 and board[0]["run_id"] == run1["id"]
    assert (await client.get("/api/v1/notifications", headers=headers)).json()[0]["kind"].startswith(
        "evaluation."
    )


async def test_provider_failures_are_per_case_and_total_failure_fails_the_run(
    independent_session_client, independent_session
):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "eval_fail")
    suite = await _suite(client, headers)
    run, job = await _start(client, session, headers, suite["id"])
    with patches({"Capital of France?": "Paris"}, fail_inputs=("Say hi",)):
        await run_job(job)
    partial = (await client.get(f"/api/v1/evaluations/runs/{run['id']}", headers=headers)).json()
    assert partial["status"] == "completed" and partial["results"][1]["error"] == "down"

    run, job = await _start(client, session, headers, suite["id"])
    with patches({}, fail_inputs=tuple(c["input"] for c in CASES)):
        await run_job(job)
    failed = (await client.get(f"/api/v1/evaluations/runs/{run['id']}", headers=headers)).json()
    assert failed["status"] == "failed" and failed["score"] is None


async def test_suite_validation_ownership_and_limits(independent_session_client):
    client = independent_session_client
    owner = await register_and_login(client, "eval_val_owner")
    other = await register_and_login(client, "eval_val_other")
    for bad in (
        [{"name": "n", "input": "i"}],
        [{"name": "n", "input": "i", "expected_contains": [" "]}],
        [],
    ):
        assert (
            await client.post(
                "/api/v1/evaluations/suites", json={"name": "s", "cases": bad}, headers=owner
            )
        ).status_code == 422
    suite = await _suite(client, owner)
    sid = suite["id"]
    for call in (
        client.get(f"/api/v1/evaluations/suites/{sid}", headers=other),
        client.post(f"/api/v1/evaluations/suites/{sid}/runs", json={"agent_id": "general_agent"}, headers=other),
        client.get(f"/api/v1/evaluations/suites/{sid}/leaderboard", headers=other),
        client.delete(f"/api/v1/evaluations/suites/{sid}", headers=other),
    ):
        assert (await call).status_code == 404
    runs_url = f"/api/v1/evaluations/suites/{sid}/runs"
    assert (await client.post(runs_url, json={"agent_id": "nope"}, headers=owner)).status_code == 422
    assert (
        await client.post(runs_url, json={"agent_id": "general_agent", "model": "x/y"}, headers=owner)
    ).status_code == 422
    # The rate limiter (per IP) is not what this part tests: reset it.
    from app.cache.redis_client import get_redis

    await get_redis().flushdb()
    for _ in range(3):
        assert (
            await client.post(runs_url, json={"agent_id": "general_agent"}, headers=owner)
        ).status_code == 202
    await get_redis().flushdb()
    # Fourth concurrent open run: the per-user cap, not the rate limit.
    capped = await client.post(runs_url, json={"agent_id": "general_agent"}, headers=owner)
    assert capped.status_code == 409

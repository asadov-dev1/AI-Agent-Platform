"""Research Lab end to end: planning, plan approval, source collection and
deduplication, evidence verification (no fabricated citations), critic
challenge, cited report, exports, library search, updates, isolation and
failure/retry behaviour. The provider and the agents' tool calls are
scripted; everything else is the real stack."""
import io
import json
import re
import zipfile
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.clients.llm.base import LLMUsage
from app.clients.llm.fallback_client import FallbackLLMClient
from app.core.config import get_settings
from app.domain.jobs.models import BackgroundJob
from app.research.wire import SearchHit, format_read_output, format_search_output
from app.workers import tasks as tasks_module
from app.workers.jobs import run_job
from tests.platform_helpers import create_project, register_and_login

SNIP_A = "Fusion plant output rose by twelve percent during 2025 at the Alpha facility"
SNIP_B = "Independent auditors confirmed that fusion plant output rose by twelve percent in 2025"
SNIP_C = "Fusion plant output fell by three percent according to the 2019 registry data"

SEARCH_Q1 = format_search_output(
    "fusion output 2025",
    [
        SearchHit("Alpha Lab report", "https://www.alpha.example/fusion?utm_source=feed", SNIP_A, "2026-09-01"),
        SearchHit("Beta news", "https://beta.example.org/news", SNIP_B, "2026-10-01"),
    ],
)
SEARCH_Q2 = format_search_output(
    "fusion output history",
    [
        SearchHit("Alpha Lab report", "https://alpha.example/fusion", SNIP_A, None),  # duplicate of the first
        SearchHit("Old registry", "https://gamma.example.net/old", SNIP_C, "2019-01-01"),
    ],
)
READ_A = format_read_output(
    "https://alpha.example/fusion", "Alpha Lab report", "2026-09-01", f"Intro. {SNIP_A}. More detail follows."
)


class Fake:
    def __init__(self, *, analyst_ok=True, no_sources=False):
        self.analyst_ok = analyst_ok
        self.no_sources = no_sources
        self.step_prompts: list[str] = []
        self.analyst_calls = 0
        self.planner_calls = 0

    def _ids(self, prompt):
        return {m.group(2): int(m.group(1)) for m in re.finditer(r"^S(\d+) \| ([^ |]+) \|", prompt, re.M)}

    async def complete(self, client, messages, **kwargs):
        text = messages[-1]["content"]
        head = messages[0]["content"]
        if "research planning engine" in head or "plan was rejected" in text:
            self.planner_calls += 1
            return json.dumps(
                {
                    "rationale": "two angles",
                    "subquestions": [
                        {"question": "How did fusion plant output change in 2025?", "focus": "official figures"},
                        {"question": "What does the historical record show?", "focus": "registries"},
                    ],
                }
            ), LLMUsage(20, 10, 30)
        if "research analyst" in head:
            self.analyst_calls += 1
            if not self.analyst_ok:
                return "I cannot do that", LLMUsage(5, 5, 10)
            ids = self._ids(head)
            a, b, c = ids["alpha.example"], ids["beta.example.org"], ids.get("gamma.example.net", 0)
            claims = [
                {"text": "Plant output rose 12% in 2025", "kind": "fact", "time_sensitive": False, "section": "Output",
                 "supporting": [{"source": f"S{a}", "quote": "output rose by twelve percent during 2025"},
                                {"source": f"S{b}", "quote": "output rose by twelve percent in 2025"}], "contradicting": []},
                {"text": "The registry says output fell by three percent", "kind": "fact", "time_sensitive": True, "section": "History",
                 "supporting": [{"source": f"S{c}", "quote": "output fell by three percent according to the 2019 registry"}], "contradicting": []},
                {"text": "Output rose by ninety percent in 2025", "kind": "fact", "section": "Output",
                 "supporting": [{"source": f"S{a}", "quote": "output rose by ninety percent during 2025"}], "contradicting": []},
                {"text": "Output was flat according to Alpha", "kind": "fact", "section": "Output",
                 "supporting": [{"source": f"S{a}", "quote": "output rose by twelve percent during 2025"}],
                 "contradicting": [{"source": f"S{c}", "quote": "output fell by three percent according to the 2019 registry"}]},
                {"text": "Output may reach 20% next year", "kind": "estimate", "section": "Outlook",
                 "supporting": [{"source": f"S{b}", "quote": "fusion plant output rose by twelve percent in 2025"}], "contradicting": []},
            ]
            return json.dumps({"claims": claims, "key_findings": [0, 4],
                               "open_questions": [{"question": "What caused the rise?", "why": "no source explains it"}]}), LLMUsage(40, 30, 70)
        if "adversarial evidence reviewer" in head:
            rows = [json.loads(line) for line in text.split("<claims>\n")[1].split("\n</claims>")[0].splitlines()]
            target = next((r for r in rows if r["status"] == "outdated"), None)
            challenges = [{"claim": 987654321, "concern": "invented id"}]
            if target:
                challenges.insert(0, {"claim": target["id"], "concern": "single 2019 registry"})
            return json.dumps({"challenges": challenges}), LLMUsage(5, 5, 10)
        return json.dumps({"passed": True, "feedback": ""}), LLMUsage(5, 5, 10)

    async def respond(self, agent, history, registry, model=None, on_tool_call=None):
        prompt = history[0]["content"]
        self.step_prompts.append(prompt)
        if "Your subquestion" in prompt and not self.no_sources:
            if "historical record" in prompt:
                await on_tool_call("web_search", {"query": "fusion output history"}, SEARCH_Q2, True)
            else:
                await on_tool_call("web_search", {"query": "fusion output 2025"}, SEARCH_Q1, True)
                await on_tool_call("web_read", {"url": "https://alpha.example/fusion"}, READ_A, True)
                await on_tool_call("web_read", {"url": "https://alpha.example/nope"}, "The page could not be fetched.", False)
        return f"findings-{len(self.step_prompts)}", LLMUsage(10, 5, 15)


@contextmanager
def scripted(fake: Fake):
    async def complete(self, messages, **kwargs):
        return await fake.complete(self, messages, **kwargs)

    async def respond(self, history, registry, model=None, on_tool_call=None):
        return await fake.respond(self, history, registry, model, on_tool_call)

    with (
        patch.object(FallbackLLMClient, "complete", new=complete),
        patch.object(tasks_module.BaseAgent, "respond_with_tools", new=respond),
    ):
        yield


@pytest.fixture(autouse=True)
def _search_configured(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "research_search_provider", "searxng")
    monkeypatch.setattr(settings, "research_search_url", "http://search.invalid")


async def _latest_job(session) -> int:
    job_id = (await session.execute(select(BackgroundJob.id).order_by(BackgroundJob.id.desc()))).scalars().first()
    await session.rollback()
    return job_id


async def _start(client, session, headers, **body):
    r = await client.post(
        "/api/v1/research",
        json={"question": "How did fusion plant output change in 2025?", "require_plan_approval": False, "depth": "quick", **body},
        headers=headers,
    )
    assert r.status_code == 202, r.text
    return r.json(), await _latest_job(session)


async def _detail(client, headers, research_id):
    r = await client.get(f"/api/v1/research/{research_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _finished(client, session, headers, fake=None, **body):
    fake = fake or Fake()
    research, job_id = await _start(client, session, headers, **body)
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    return research, fake


async def test_research_end_to_end_cited_verified_report(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "res_owner")
    project_id = await create_project(client, headers, "resproj")
    research, fake = await _finished(client, session, headers, project_id=project_id)

    done = await _detail(client, headers, research["id"])
    assert done["status"] == "completed" and done["report_status"] == "ready", (done["run"]["error"], done["run"]["decisions"][-3:], done["report_error"])
    # planning produced structured subquestions and a scout-per-subquestion DAG + fact checker
    assert [q["id"] for q in done["subquestions"]] == ["q1", "q2"]
    steps = done["run"]["definition"]["steps"]
    assert [s["agent_id"] for s in steps] == ["source_scout_agent", "source_scout_agent", "fact_checker_agent"]
    assert steps[2]["depends_on"] == ["q1", "q2"]
    assert all(s["review"] is not None for s in steps)

    # source library: 4 discoveries + 1 read of the same page -> 3 distinct sources, with provenance
    sources = (await client.get(f"/api/v1/research/{research['id']}/sources", headers=headers)).json()
    assert sorted(s["domain"] for s in sources) == ["alpha.example", "beta.example.org", "gamma.example.net"]
    alpha = next(s for s in sources if s["domain"] == "alpha.example")
    assert alpha["fetched"] is True and alpha["published_at"].startswith("2026-09-01")
    assert {p["step_id"] for p in alpha["provenance"]} == {"q1", "q2"}
    assert {p["tool"] for p in alpha["provenance"]} == {"web_search", "web_read"}
    assert done["source_count"] == 3

    # claims: statuses follow the evidence; the fabricated quote cannot be cited
    claims = {c["claim_text"]: c for c in (await client.get(f"/api/v1/research/{research['id']}/claims", headers=headers)).json()}
    assert claims["Plant output rose 12% in 2025"]["status"] == "verified"
    assert claims["The registry says output fell by three percent"]["status"] == "outdated"
    assert claims["Output rose by ninety percent in 2025"]["status"] == "unsupported"
    assert claims["Output was flat according to Alpha"]["status"] == "contradicted"
    assert claims["Output may reach 20% next year"]["kind"] == "estimate"
    assert claims["The registry says output fell by three percent"]["challenge"] == "single 2019 registry"
    assert sum(1 for c in claims.values() if c["challenge"]) == 1  # the invented claim id was ignored

    report = done["report"]
    blocks = done["document"]
    assert blocks[0] == {"kind": "title", "text": done["title"]}
    assert any(b["kind"] == "li" and b["text"].startswith("[1] ") for b in blocks)
    assert report["critic"]["outcome"] == "challenged" and report["stats"]["sources_total"] == 3
    md = (await client.get(f"/api/v1/research/{research['id']}/export?format=md", headers=headers))
    text = md.text
    assert "[Fact · verified by independent sources] Plant output rose 12% in 2025 [1][2]" in text
    assert "[Estimate" in text and "Conflicting evidence" in text and "Unsupported claims" in text
    assert "ninety percent in 2025 —" in text.split("Unsupported claims")[1]
    assert "What caused the rise?" in text and "## Sources" in text
    assert "https://www.alpha.example/fusion " in text and "utm_source" not in text
    assert md.headers["content-disposition"].startswith("attachment;") and md.headers["x-content-type-options"] == "nosniff"

    docx = await client.get(f"/api/v1/research/{research['id']}/export?format=docx", headers=headers)
    assert docx.status_code == 200 and "wordprocessingml" in docx.headers["content-type"]
    assert "Plant output rose 12%" in zipfile.ZipFile(io.BytesIO(docx.content)).read("word/document.xml").decode()
    pdf = await client.get(f"/api/v1/research/{research['id']}/export?format=pdf", headers=headers)
    assert pdf.content.startswith(b"%PDF")
    assert (await client.get(f"/api/v1/research/{research['id']}/export?format=exe", headers=headers)).status_code == 422

    # the goal run's output is the report; evidence is searchable
    run = (await client.get(f"/api/v1/workflow-runs/{research['run_id']}", headers=headers)).json()
    assert run["output"].startswith("# ") and "[1]" in run["output"]
    found = (await client.get("/api/v1/research/sources?q=registry", headers=headers)).json()
    assert [s["domain"] for s in found] == ["gamma.example.net"]
    by_domain = (await client.get("/api/v1/research/sources?domain=beta.example.org", headers=headers)).json()
    assert len(by_domain) == 1
    hits = (await client.get("/api/v1/research/claims?q=ninety&status=unsupported", headers=headers)).json()
    assert len(hits) == 1
    detail = (await client.get(f"/api/v1/research/sources/{alpha['id']}", headers=headers)).json()
    assert SNIP_A in detail["content"]
    listing = (await client.get("/api/v1/research?q=fusion", headers=headers)).json()
    assert [r["id"] for r in listing] == [research["id"]] and listing[0]["source_count"] == 3


async def test_research_is_private_to_its_owner(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    owner = await register_and_login(client, "res_priv_a")
    other = await register_and_login(client, "res_priv_b")
    research, _ = await _finished(client, session, owner)
    rid = research["id"]
    for path in (f"/{rid}", f"/{rid}/sources", f"/{rid}/claims", f"/{rid}/export?format=md"):
        assert (await client.get(f"/api/v1/research{path}", headers=other)).status_code == 404
    source_id = (await client.get(f"/api/v1/research/{rid}/sources", headers=owner)).json()[0]["id"]
    assert (await client.get(f"/api/v1/research/sources/{source_id}", headers=other)).status_code == 404
    assert (await client.get("/api/v1/research", headers=other)).json() == []
    assert (await client.get("/api/v1/research/sources?q=fusion", headers=other)).json() == []
    assert (await client.delete(f"/api/v1/research/{rid}", headers=other)).status_code == 404
    assert (await client.post(f"/api/v1/research/{rid}/update", json={}, headers=other)).status_code == 404
    assert (await client.get("/api/v1/research")).status_code in (401, 403)


async def test_research_refused_without_search_provider(independent_session_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "research_search_provider", "")
    headers = await register_and_login(independent_session_client, "res_nosearch")
    r = await independent_session_client.post(
        "/api/v1/research", json={"question": "Anything at all please"}, headers=headers
    )
    assert r.status_code == 409 and "not configured" in r.json()["message"]


async def test_plan_approval_and_edit_reuse_goal_run_controls(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "res_plan")
    research, job_id = await _start(client, session, headers, require_plan_approval=True)
    fake = Fake()
    with scripted(fake):
        assert await run_job(job_id) == "completed"  # planning parks the run
    parked = await _detail(client, headers, research["id"])
    assert parked["status"] == "planned" and parked["report_status"] == "pending"
    steps = parked["run"]["definition"]["steps"]
    assert len(steps) == 3 and fake.step_prompts == []
    # still live: cannot be deleted
    assert (await client.delete(f"/api/v1/research/{research['id']}", headers=headers)).status_code == 409

    # edit through the existing plan endpoint: drop the second scout
    edited = [s for s in steps if s["id"] != "q2"]
    edited[-1] = {**edited[-1], "depends_on": ["q1"], "prompt": "Check {{steps.q1.output}}"}
    r = await client.put(f"/api/v1/workflow-runs/{research['run_id']}/plan", json={"definition": {"steps": edited}}, headers=headers)
    assert r.status_code == 200, r.text
    r = await client.post(f"/api/v1/workflow-runs/{research['run_id']}/plan/approve", json={}, headers=headers)
    assert r.status_code == 202, r.text
    job_id = await _latest_job(session)
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    done = await _detail(client, headers, research["id"])
    assert done["status"] == "completed" and done["report_status"] == "ready"
    assert [s["id"] for s in done["run"]["step_results"]] == ["q1", "verify"]


async def test_update_carries_sources_and_records_lineage(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "res_update")
    first, _ = await _finished(client, session, headers)
    r = await client.post(
        f"/api/v1/research/{first['id']}/update",
        json={"require_plan_approval": False, "question": "How did fusion output change since 2025?"},
        headers=headers,
    )
    assert r.status_code == 202, r.text
    child = r.json()
    assert child["parent_id"] == first["id"] and child["title"].endswith("(update)")
    carried = (await client.get(f"/api/v1/research/{child['id']}/sources", headers=headers)).json()
    assert len(carried) == 3 and all(s["carried_from_id"] == first["id"] for s in carried)
    assert any("carried_from" in p for s in carried for p in s["provenance"])
    job_id = await _latest_job(session)
    fake = Fake()
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    done = await _detail(client, headers, child["id"])
    assert done["report_status"] == "ready" and done["source_count"] == 3  # re-found sources merge, not duplicate
    assert "earlier research" in fake.step_prompts[0] or fake.planner_calls == 1
    # an unfinished research cannot be updated
    pending, _ = await _start(client, session, headers)
    assert (await client.post(f"/api/v1/research/{pending['id']}/update", json={}, headers=headers)).status_code == 409


async def test_report_failure_is_reported_and_retry_reuses_completed_steps(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "res_retry")
    research, job_id = await _start(client, session, headers)
    fake = Fake(analyst_ok=False)
    with scripted(fake):
        assert await run_job(job_id) in ("completed", "failed")
    failed = await _detail(client, headers, research["id"])
    assert failed["status"] == "failed" and failed["report_status"] == "failed"
    assert "Report generation failed" in failed["run"]["error"] and failed["report_error"]
    assert failed["report"] is None
    assert (await client.get(f"/api/v1/research/{research['id']}/export?format=md", headers=headers)).status_code == 409

    steps_run = len(fake.step_prompts)
    r = await client.post(f"/api/v1/workflow-runs/{research['run_id']}/retry", json={}, headers=headers)
    assert r.status_code == 202, r.text
    job_id = await _latest_job(session)
    fake.analyst_ok = True
    with scripted(fake):
        assert await run_job(job_id) == "completed"
    done = await _detail(client, headers, research["id"])
    assert done["status"] == "completed" and done["report_status"] == "ready"
    assert len(fake.step_prompts) == steps_run  # no step re-executed; only the report was retried


async def test_no_sources_fails_instead_of_inventing_a_report(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "res_nosrc")
    research, job_id = await _start(client, session, headers)
    fake = Fake(no_sources=True)
    with scripted(fake):
        await run_job(job_id)
    failed = await _detail(client, headers, research["id"])
    assert failed["status"] == "failed" and "No sources were collected" in failed["run"]["error"]
    assert failed["report"] is None and fake.analyst_calls == 0


async def test_rename_and_delete(independent_session_client, independent_session):
    client, session = independent_session_client, independent_session
    headers = await register_and_login(client, "res_del")
    research, _ = await _finished(client, session, headers)
    r = await client.patch(f"/api/v1/research/{research['id']}", json={"title": "Fusion 2025"}, headers=headers)
    assert r.status_code == 200 and r.json()["title"] == "Fusion 2025"
    assert (await client.delete(f"/api/v1/research/{research['id']}", headers=headers)).status_code == 204
    assert (await client.get(f"/api/v1/research/{research['id']}", headers=headers)).status_code == 404
    assert (await client.get("/api/v1/research/sources?q=registry", headers=headers)).json() == []

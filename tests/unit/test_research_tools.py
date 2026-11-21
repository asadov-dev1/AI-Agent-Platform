"""web_search / web_read tools and the research planner. No network:
the provider and the page fetch are replaced."""
import json

import pytest

from app.agents.planner import PlanningError
from app.agents.research_planner import ResearchPlanner, build_definition
from app.clients.llm.base import LLMUsage
from app.core.config import Settings, get_settings
from app.research.wire import parse_read_output, parse_search_output
from app.tools import web_search_tool
from app.tools.base import ToolExecutionError
from app.tools.http_fetch_tool import FetchedPage
from app.tools.registry import ToolRegistry
from app.tools.web_search_tool import WebReadTool, WebSearchTool


def test_tools_registered_with_expected_risk_and_no_approval():
    registry = ToolRegistry()
    search, read = registry.get("web_search"), registry.get("web_read")
    assert search.risk_level.value == "low" and read.risk_level.value == "medium"
    assert not search.requires_approval and not read.requires_approval
    # only the research agents may use them (research_agent since af919a3:
    # web research for goal runs/workflows without approval-only http_fetch).
    # Exact equality: any other agent gaining web_read must fail this test.
    from app.agents.registry import list_builtin_agents

    holders = {a.id for a in list_builtin_agents() if a.allowed_tool_ids and "web_read" in a.allowed_tool_ids}
    assert holders == {"research_agent", "source_scout_agent", "fact_checker_agent"}


async def test_web_search_not_configured_never_fabricates(monkeypatch):
    monkeypatch.setattr(get_settings(), "research_search_provider", "")
    with pytest.raises(ToolExecutionError, match="not configured"):
        await WebSearchTool().execute({"query": "anything"})


async def test_web_search_searxng_parses_results(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "research_search_provider", "searxng")
    monkeypatch.setattr(settings, "research_search_url", "http://search.invalid/")
    seen = {}

    async def fake_get(url, *, params, headers, timeout):
        seen.update(url=url, params=params)
        return {"results": [
            {"title": "T1", "url": "https://a.example/1", "content": "c1", "publishedDate": "2025-01-02T00:00:00"},
            {"title": "bad scheme", "url": "javascript:alert(1)", "content": ""},
            {"title": "T2", "url": "http://b.example/2", "content": "c2"},
            {"no": "url"},
        ]}

    monkeypatch.setattr(web_search_tool, "_get_json", fake_get)
    out = await WebSearchTool().execute({"query": "fusion", "recency": "year"})
    assert seen["url"] == "http://search.invalid/search" and seen["params"]["time_range"] == "year"
    hits = parse_search_output(out)
    assert [(h.title, h.url, h.published) for h in hits] == [
        ("T1", "https://a.example/1", "2025-01-02"), ("T2", "http://b.example/2", None)]


async def test_web_search_brave_uses_token_header(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "research_search_provider", "brave")
    monkeypatch.setattr(settings, "research_search_api_key", "k-123")
    seen = {}

    async def fake_get(url, *, params, headers, timeout):
        seen.update(url=url, headers=headers, params=params)
        return {"web": {"results": [{"title": "B", "url": "https://b.example/", "description": "d", "page_age": "2024-02-03T00:00:00"}]}}

    monkeypatch.setattr(web_search_tool, "_get_json", fake_get)
    out = await WebSearchTool().execute({"query": "fusion", "recency": "week"})
    assert seen["url"].startswith("https://api.search.brave.com/") and seen["headers"]["X-Subscription-Token"] == "k-123"
    assert seen["params"]["freshness"] == "pw" and "k-123" not in out
    assert parse_search_output(out)[0].published == "2024-02-03"


def test_search_provider_settings_are_validated():
    base = get_settings().model_dump()
    base.update(research_search_url=None, research_search_api_key=None)
    with pytest.raises(ValueError, match="RESEARCH_SEARCH_URL"):
        Settings(**{**base, "research_search_provider": "searxng"})
    with pytest.raises(ValueError, match="RESEARCH_SEARCH_API_KEY"):
        Settings(**{**base, "research_search_provider": "brave"})
    with pytest.raises(ValueError):
        Settings(**{**base, "research_search_provider": "bing"})
    Settings(**{**base, "research_search_provider": "searxng", "research_search_url": "http://s"})


async def test_web_read_returns_text_title_and_page_stated_date(monkeypatch):
    html = ('<html><head><title> My  Page </title><meta property="article:published_time" content="2024-06-07"></head>'
            "<body><script>evil()</script><p>Hello world</p></body></html>")

    async def fake_fetch(url):
        return FetchedPage("a.example", "/p?x=1", "text/html; charset=utf-8", html)

    monkeypatch.setattr(web_search_tool, "fetch_public_page", fake_fetch)
    page = parse_read_output(await WebReadTool().execute({"url": "https://a.example/p?x=1"}))
    assert page is not None and page.url == "https://a.example/p?x=1"
    assert (page.title, page.published) == ("My Page", "2024-06-07")
    assert "Hello world" in page.text and "evil" not in page.text


async def test_web_read_keeps_ssrf_protection():
    for url in ("http://example.com/", "https://127.0.0.1/", "https://example.com:8443/"):
        with pytest.raises(ToolExecutionError):
            await WebReadTool().execute({"url": url})


class _Llm:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = 0

    async def complete(self, messages, **kwargs):
        self.calls += 1
        return self.replies.pop(0), LLMUsage(10, 5, 15)


def _plan_json(n, **extra):
    return json.dumps({"rationale": "r", "subquestions": [
        {"question": f"What is aspect number {i} of the topic?", "focus": "f"} for i in range(n)], **extra})


async def test_planner_builds_scouts_plus_checker_and_validates_the_dag():
    plan = await ResearchPlanner(_Llm(_plan_json(4))).plan(
        "q", depth="standard", max_subquestions=6, max_steps=10, max_revisions=2)
    steps = plan.definition["steps"]
    assert [s["agent_id"] for s in steps] == ["source_scout_agent"] * 4 + ["fact_checker_agent"]
    assert steps[-1]["depends_on"] == ["q1", "q2", "q3", "q4"]
    assert all(s["review"]["max_revisions"] == 1 for s in steps)
    assert len(plan.subquestions) == 4 and plan.usage.total_tokens == 15


async def test_planner_repairs_once_then_fails_closed():
    llm = _Llm("nope", _plan_json(1))
    with pytest.raises(PlanningError):
        await ResearchPlanner(llm).plan("q", depth="standard", max_subquestions=6, max_steps=10, max_revisions=1)
    assert llm.calls == 2
    ok = await ResearchPlanner(_Llm("nope", _plan_json(3))).plan(
        "q", depth="standard", max_subquestions=6, max_steps=10, max_revisions=1)
    assert len(ok.subquestions) == 3


async def test_planner_respects_the_step_cap_and_neutralises_placeholders():
    with pytest.raises(PlanningError):
        await ResearchPlanner(_Llm(_plan_json(5), _plan_json(5))).plan(
            "q", depth="deep", max_subquestions=10, max_steps=4, max_revisions=1)
    injected = json.dumps({"subquestions": [
        {"question": "What is {{steps.zzz.output}} really about?", "focus": "{{input}}"},
        {"question": "A second distinct question here", "focus": ""}]})
    plan = await ResearchPlanner(_Llm(injected)).plan("q", depth="quick", max_subquestions=6, max_steps=10, max_revisions=1)
    assert "{{steps.zzz" not in json.dumps(plan.definition)
    assert build_definition(plan.subquestions, 0)["steps"][0]["review"]["max_revisions"] == 0

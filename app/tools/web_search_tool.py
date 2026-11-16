"""Research tools: ``web_search`` and ``web_read``.

* ``web_search`` queries the operator-configured search provider
  (SearXNG or Brave) and returns title, URL, publication date (when the
  provider supplies one) and snippet per result. With no provider
  configured it fails with a clear message -- it never fabricates
  results. The provider endpoint is chosen by the operator, not the
  model, so the model cannot aim it anywhere; only the query is
  model-controlled.
* ``web_read`` fetches one public page through the same SSRF-hardened
  path as ``http_fetch`` (https only, vetted public IP, no redirects,
  bounded text) and returns the text plus the page's own publication
  date. Unlike ``http_fetch`` it needs no per-call approval: a research
  run is approved as a whole plan, and only the research agents are
  granted it. URLs are not restricted to search results, so a prompt
  injected into a page could try to smuggle data out in a URL; the
  research agents hold no secrets and see only public page text and the
  user's question, which bounds that risk.

Both outputs use the line format of app/research/wire.py, which the
worker parses from the platform's own tool-call record to build the
source library.
"""
from typing import Any

import httpx

from app.core.config import Settings, get_settings
from app.research.wire import (
    SearchHit,
    extract_published,
    extract_title,
    format_read_output,
    format_search_output,
    iso_date,
    one_line,
    provider_json,
)
from app.tools.base import Tool, ToolExecutionError, ToolRiskLevel
from app.tools.http_fetch_tool import fetch_public_page, to_plain_text

_FRESHNESS_SEARXNG = {"week": "month", "month": "month", "year": "year"}
_FRESHNESS_BRAVE = {"week": "pw", "month": "pm", "year": "py"}
_MAX_PROVIDER_BYTES = 1_000_000


def search_configured(settings: Settings) -> bool:
    return bool(settings.research_search_provider)


async def _get_json(url: str, *, params: dict, headers: dict, timeout: float) -> object:
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            response = await client.get(url, params=params, headers=headers)
    except httpx.HTTPError as exc:
        raise ToolExecutionError("The search provider could not be reached.") from exc
    if response.status_code == 429:
        raise ToolExecutionError("The search provider is rate limiting requests; try again later.")
    if response.status_code >= 400:
        raise ToolExecutionError(f"The search provider answered with status {response.status_code}.")
    if len(response.content) > _MAX_PROVIDER_BYTES:
        raise ToolExecutionError("The search provider's response was too large.")
    data = provider_json(response.text)
    if not isinstance(data, dict):
        raise ToolExecutionError("The search provider returned an unreadable response.")
    return data


def _hits_from_searxng(data: dict, limit: int) -> list[SearchHit]:
    hits = []
    for item in data.get("results", []) if isinstance(data.get("results"), list) else []:
        if isinstance(item, dict) and isinstance(item.get("url"), str):
            hits.append(
                SearchHit(
                    title=one_line(item.get("title"), 300),
                    url=item["url"],
                    snippet=one_line(item.get("content"), 500),
                    published=iso_date(item.get("publishedDate")),
                )
            )
    return hits[:limit]


def _hits_from_brave(data: dict, limit: int) -> list[SearchHit]:
    web = data.get("web")
    rows = web.get("results", []) if isinstance(web, dict) else []
    hits = []
    for item in rows if isinstance(rows, list) else []:
        if isinstance(item, dict) and isinstance(item.get("url"), str):
            hits.append(
                SearchHit(
                    title=one_line(item.get("title"), 300),
                    url=item["url"],
                    snippet=one_line(item.get("description"), 500),
                    published=iso_date(item.get("page_age")),
                )
            )
    return hits[:limit]


async def run_search(settings: Settings, query: str, recency: str) -> list[SearchHit]:
    limit = settings.research_search_max_results
    timeout = settings.research_search_timeout_seconds
    provider = settings.research_search_provider
    if provider == "searxng":
        params = {"q": query, "format": "json", "categories": "general", "safesearch": "1"}
        if recency in _FRESHNESS_SEARXNG:
            params["time_range"] = _FRESHNESS_SEARXNG[recency]
        base = (settings.research_search_url or "").rstrip("/")
        data = await _get_json(f"{base}/search", params=params, headers={}, timeout=timeout)
        hits = _hits_from_searxng(data, limit)  # type: ignore[arg-type]
    elif provider == "brave":
        params = {"q": query, "count": limit}
        if recency in _FRESHNESS_BRAVE:
            params["freshness"] = _FRESHNESS_BRAVE[recency]
        data = await _get_json(
            "https://api.search.brave.com/res/v1/web/search",
            params=params,
            headers={"X-Subscription-Token": settings.research_search_api_key or "", "Accept": "application/json"},
            timeout=timeout,
        )
        hits = _hits_from_brave(data, limit)  # type: ignore[arg-type]
    else:
        raise ToolExecutionError("Web search is not configured on this platform.")
    return [hit for hit in hits if hit.url.startswith(("http://", "https://"))]


class WebSearchTool(Tool):
    id = "web_search"
    description = (
        "Searches the web and returns result titles, URLs, publication dates (when known) "
        "and snippets. Use specific queries; run several different queries to find "
        "independent sources. Cite only URLs returned by this tool or by web_read."
    )
    risk_level = ToolRiskLevel.low
    input_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 3, "maxLength": 300},
            "recency": {"type": "string", "enum": ["any", "week", "month", "year"]},
        },
        "required": ["query"],
        "additionalProperties": False,
    }

    async def execute(self, arguments: dict[str, Any], *args: Any) -> str:
        settings = get_settings()
        if not search_configured(settings):
            raise ToolExecutionError("Web search is not configured on this platform.")
        query = arguments["query"].strip()
        hits = await run_search(settings, query, arguments.get("recency", "any"))
        if not hits:
            return format_search_output(query, [])
        return format_search_output(query, hits)


class WebReadTool(Tool):
    id = "web_read"
    description = (
        "Reads the text of one public https:// page (for example a result of web_search) "
        "and returns it with its title and publication date when the page states one. "
        "Use it to confirm a claim against the actual page before citing it."
    )
    risk_level = ToolRiskLevel.medium
    input_schema = {
        "type": "object",
        "properties": {"url": {"type": "string", "minLength": 12, "maxLength": 2000}},
        "required": ["url"],
        "additionalProperties": False,
    }

    async def execute(self, arguments: dict[str, Any], *args: Any) -> str:
        settings = get_settings()
        page = await fetch_public_page(arguments["url"])
        text = to_plain_text(page.body, page.content_type)[: settings.research_read_max_chars]
        html_like = "html" in page.content_type
        return format_read_output(
            f"https://{page.host}{page.path}",
            extract_title(page.body) if html_like else "",
            extract_published(page.body) if html_like else None,
            text,
        )

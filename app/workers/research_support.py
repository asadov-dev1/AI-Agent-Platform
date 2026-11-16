"""Research Lab support for goal runs with ``config.mode == "research"``,
called from the workflow-run handler:

* ``ingest_tool_evidence`` -- fills the source library from the platform's
  own tool-call record (web_search / web_read outputs): URL, title,
  publication date, snippet/text, deduplicated by canonical URL, with the
  discovering step and query kept as provenance.
* ``finalize_research`` -- after the plan's steps finished: analyst ->
  deterministic verification -> critic challenge -> stored claims and a
  cited, structured report (and its Markdown form, which becomes the
  run's output).

Nothing here talks to the network or fabricates evidence: citations
survive only if the source is in the library and the quote is in its
stored text.
"""
import hashlib
from datetime import datetime, timezone

from app.agents.research_analyst import EvidenceChallenger, ResearchAnalyst, ResearchError
from app.clients.llm.base import LLMUsage
from app.core.config import Settings
from app.core.logging import get_logger
from app.domain.research.models import ResearchSession
from app.repositories.research_repository import ResearchRepository
from app.research.report import build_report, render_markdown
from app.research.urls import canonicalize_url, clean_url, host_of, url_hash
from app.research.verification import SourceView, normalize, verify_all
from app.research.wire import parse_date, parse_read_output, parse_search_output
from app.schemas.review import ToolEvidence

logger = get_logger(__name__)


def _content_hash(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


async def ingest_tool_evidence(
    session, settings: Settings, research: ResearchSession, step_id: str, items: list[ToolEvidence]
) -> int:
    """Adds the sources a step's tool calls returned. Returns how many new
    sources were created. Never raises on malformed tool output."""
    repo = ResearchRepository(session)
    created = 0
    now = datetime.now(timezone.utc).isoformat()
    for item in items:
        if not item.succeeded or item.tool_id not in ("web_search", "web_read"):
            continue
        entries: list[dict] = []
        if item.tool_id == "web_search":
            query = item.arguments.get("query") if isinstance(item.arguments.get("query"), str) else ""
            for hit in parse_search_output(item.output):
                entries.append(
                    {
                        "url": hit.url,
                        "title": hit.title if hit.title != "(untitled)" else "",
                        "published": hit.published,
                        "snippet": hit.snippet,
                        "content": None,
                        "provenance": {"step_id": step_id, "tool": "web_search", "query": query[:300], "at": now},
                    }
                )
        else:
            page = parse_read_output(item.output)
            if page is not None:
                entries.append(
                    {
                        "url": page.url,
                        "title": page.title if page.title != "(untitled)" else "",
                        "published": page.published,
                        "snippet": "",
                        "content": page.text[: settings.research_source_content_chars],
                        "provenance": {"step_id": step_id, "tool": "web_read", "at": now},
                    }
                )
        for entry in entries:
            canonical = canonicalize_url(entry["url"])
            if canonical is None:
                continue
            content = entry["content"]
            row, was_created = await repo.upsert_source(
                research_id=research.id,
                owner_id=research.owner_id,
                url=clean_url(entry["url"]),
                canonical_url=canonical,
                url_hash=url_hash(canonical),
                domain=host_of(canonical),
                title=entry["title"],
                published_at=parse_date(entry["published"]),
                snippet=entry["snippet"],
                content=content,
                content_hash=_content_hash(content) if content else None,
                provenance=entry["provenance"],
                max_sources=settings.research_max_sources,
            )
            created += int(was_created and row is not None)
    return created


def _source_view(source) -> SourceView:
    return SourceView(
        id=source.id,
        domain=source.domain,
        title=source.title or "",
        published_at=source.published_at,
        text=" ".join([source.title or "", source.snippet or "", source.content or ""]),
        content_hash=source.content_hash,
    )


def _source_dict(source) -> dict:
    return {
        "id": source.id,
        "title": source.title or "",
        "url": source.url,
        "domain": source.domain,
        "published_at": source.published_at.isoformat() if source.published_at else None,
        "retrieved_at": source.retrieved_at.isoformat() if source.retrieved_at else datetime.now(timezone.utc).isoformat(),
        "fetched": bool(source.fetched),
    }


async def finalize_research(
    session,
    settings: Settings,
    research: ResearchSession,
    step_outputs: list[tuple[str, str]],
    *,
    analyst_client,
    analyst_model: str | None,
    critic_client,
    critic_model: str | None,
) -> tuple[str, LLMUsage]:
    """Builds and stores the report; returns (markdown, usage). Raises
    ResearchError (report_status is then 'failed' with the reason)."""
    repo = ResearchRepository(session)
    usage = LLMUsage()
    try:
        sources = await repo.list_sources(research.id, research.owner_id)
        if not sources:
            raise ResearchError(
                "No sources were collected, so there is nothing to cite. Check that web search is "
                "configured and retry the run."
            )
        analysis, used = await ResearchAnalyst(analyst_client, analyst_model).analyze(
            question=research.question,
            subquestions=list(research.subquestions or []),
            step_outputs=step_outputs,
            sources=sources,
        )
        usage.input_tokens += used.input_tokens
        usage.output_tokens += used.output_tokens
        usage.total_tokens += used.total_tokens

        views = {s.id: _source_view(s) for s in sources}
        verified = verify_all(analysis, views, outdated_after_days=settings.research_outdated_after_days)
        rows = [
            {
                "claim_text": v.text,
                "kind": v.kind,
                "status": v.status,
                "time_sensitive": v.time_sensitive,
                "section": v.section,
                "supporting": [{"source_id": c.source_id, "quote": c.quote} for c in v.supporting],
                "contradicting": [{"source_id": c.source_id, "quote": c.quote} for c in v.contradicting],
                "independent_domains": v.independent_domains,
                "note": v.note,
            }
            for v in verified
        ]
        claim_rows = await repo.replace_claims(research.id, research.owner_id, rows)
        id_by_index = {v.index: row.id for v, row in zip(verified, claim_rows)}

        # The critic attacks the evidence of every claim that rests on it.
        by_id = {s.id: s for s in sources}
        challengeable = [
            {
                "id": row.id,
                "text": row.claim_text,
                "status": row.status,
                "independent_domains": row.independent_domains,
                "sources": [
                    {
                        "title": by_id[c["source_id"]].title,
                        "domain": by_id[c["source_id"]].domain,
                        "date": by_id[c["source_id"]].published_at.date().isoformat()
                        if by_id[c["source_id"]].published_at
                        else None,
                    }
                    for c in row.supporting
                ],
            }
            for row in claim_rows
            if row.status in ("verified", "single_source", "outdated")
        ]
        challenger = EvidenceChallenger(critic_client, critic_model)
        concerns, used = await challenger.challenge(challengeable)
        usage.input_tokens += used.input_tokens
        usage.output_tokens += used.output_tokens
        usage.total_tokens += used.total_tokens
        for row in claim_rows:
            row.challenge = concerns.get(row.id)
        await session.flush()

        claims = [
            {
                "id": row.id,
                "text": row.claim_text,
                "kind": row.kind,
                "status": row.status,
                "time_sensitive": row.time_sensitive,
                "section": row.section,
                "supporting": row.supporting,
                "contradicting": row.contradicting,
                "independent_domains": row.independent_domains,
                "note": row.note,
                "challenge": row.challenge,
            }
            for row in claim_rows
        ]
        critic = {
            "outcome": "skipped" if challenger.last_failure else ("challenged" if concerns else "no_concerns"),
            "model": critic_model,
            "concerns": len(concerns),
            **({"note": challenger.last_failure} if challenger.last_failure else {}),
        }
        report = build_report(
            title=research.title,
            question=research.question,
            claims=claims,
            key_finding_ids=[id_by_index[i] for i in analysis.key_findings if i in id_by_index],
            open_questions=analysis.open_questions,
            sources=[_source_dict(s) for s in sources],
            critic=critic,
            parent_id=research.parent_id,
        )
        markdown = render_markdown(report)
    except ResearchError as exc:
        research.report_status = "failed"
        research.report_error = exc.message[:1000]
        raise
    research.report = report
    research.report_markdown = markdown
    research.report_status = "ready"
    research.report_error = None
    research.report_generated_at = datetime.now(timezone.utc)
    await session.flush()
    return markdown, usage

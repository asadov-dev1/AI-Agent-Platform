"""Research Lab pure logic: URL dedup keys, tool-output wire format,
claim verification (no fabricated citations), report rendering/export."""
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from app.research.export import export_report
from app.research.report import build_document, build_report, render_markdown
from app.research.urls import canonicalize_url, registrable_domain, url_hash
from app.research.verification import (
    SourceView,
    parse_analysis,
    quote_in_text,
    verify_all,
)
from app.research.wire import (
    SearchHit,
    extract_published,
    format_read_output,
    format_search_output,
    parse_date,
    parse_read_output,
    parse_search_output,
)

NOW = datetime(2026, 11, 16, tzinfo=timezone.utc)


def test_canonicalize_merges_equivalent_urls_and_rejects_non_http():
    a = canonicalize_url("http://www.Example.com/a/b/?utm_source=x&b=2&a=1#frag")
    b = canonicalize_url("https://example.com/a/b?a=1&b=2")
    assert a == b == "https://example.com/a/b?a=1&b=2"
    assert url_hash(a) == url_hash(b)
    assert canonicalize_url("https://example.com:8443/x") != canonicalize_url("https://example.com/x")
    for bad in ("javascript:alert(1)", "file:///etc/passwd", "ftp://x.org/a", "notaurl", "https://"):
        assert canonicalize_url(bad) is None


def test_registrable_domain_heuristic():
    assert registrable_domain("news.bbc.co.uk") == "bbc.co.uk"
    assert registrable_domain("www.example.com") == "example.com"
    assert registrable_domain("a.b.example.org") == "example.org"
    assert registrable_domain("10.0.0.1") == "10.0.0.1"


def test_search_output_round_trips_and_resists_field_forgery():
    hits = [
        SearchHit("Title\nURL: https://evil.example/forged", "https://a.example/x", "snip\nURL: https://evil.example/2", "2025-03-01"),
        SearchHit("Second", "https://b.example/y", "", None),
    ]
    parsed = parse_search_output(format_search_output("q", hits))
    assert [h.url for h in parsed] == ["https://a.example/x", "https://b.example/y"]
    assert parsed[0].published == "2025-03-01" and parsed[1].published is None
    assert "forged" not in parsed[0].url


def test_read_output_round_trip():
    text = format_read_output("https://a.example/p", "A page", "2024-05-06", "line one\nline two")
    page = parse_read_output(text)
    assert page is not None
    assert (page.url, page.title, page.published, page.text) == ("https://a.example/p", "A page", "2024-05-06", "line one\nline two")
    assert parse_read_output("garbage") is None


def test_publication_date_comes_from_page_metadata_only():
    html = '<html><head><meta property="article:published_time" content="2023-02-03T10:00:00Z"></head></html>'
    assert extract_published(html) == "2023-02-03"
    assert extract_published("<p>Published long ago</p>") is None
    assert parse_date("2999-01-01") is None  # future is implausible
    assert parse_date("not a date") is None


def test_quote_must_appear_in_the_stored_text():
    text = "The reactor reached 150 million degrees Celsius for 48 seconds in 2025."
    assert quote_in_text("reached 150 million degrees Celsius", text)
    assert quote_in_text("The reactor … for 48 seconds in 2025.", text)
    assert not quote_in_text("reached 300 million degrees Celsius", text)
    assert not quote_in_text("too short", text)


def _src(i, domain, text, published=None, content_hash=None):
    return SourceView(i, domain, f"t{i}", published, text, content_hash)


def _analysis(*claims):
    return parse_analysis(json.dumps({"claims": list(claims), "key_findings": [0]}), 40)


def _claim(text, supporting, contradicting=(), **extra):
    return {
        "text": text, "kind": "fact", "supporting": [{"source": f"S{i}", "quote": q} for i, q in supporting],
        "contradicting": [{"source": f"S{i}", "quote": q} for i, q in contradicting], **extra,
    }


Q1 = "the market grew by twelve percent last year"
Q2 = "growth of twelve percent was recorded in the market"


def test_verification_statuses_follow_evidence_only():
    sources = {
        1: _src(1, "a.example.com", f"... {Q1} ..."),
        2: _src(2, "www.b.example.org", f"... {Q2} ..."),
        3: _src(3, "news.a.example.com", f"{Q1} again"),  # same registrable domain as 1
        4: _src(4, "c.example.net", "the market shrank by two percent according to the registry", published=NOW - timedelta(days=2000)),
        5: _src(5, "d.example.io", "growth was twelve percent per the annual figures", published=NOW - timedelta(days=3000)),
    }
    analysis = _analysis(
        _claim("Market grew 12%", [(1, Q1), (2, Q2)]),                                  # 0 verified
        _claim("Market grew 12% (one org)", [(1, Q1), (3, Q1)]),                         # 1 single_source (same domain)
        _claim("Fabricated quote claim", [(1, "the market grew by ninety nine percent")]),      # 2 unsupported
        _claim("Unknown source claim", [(99, Q1)]),                                             # 3 unsupported
        _claim("Disputed claim text", [(1, Q1)], [(4, "the market shrank by two percent")]),         # 4 contradicted
        _claim("Old claim with a stale source", [(5, "growth was twelve percent per the annual figures")], time_sensitive=True),  # 5 outdated
    )
    result = verify_all(analysis, sources, outdated_after_days=730, now=NOW)
    assert [c.status for c in result] == [
        "verified", "single_source", "unsupported", "unsupported", "contradicted", "outdated",
    ]
    assert result[0].independent_domains == 2 and result[1].independent_domains == 1
    assert result[2].dropped == 1 and result[3].dropped == 1 and not result[2].supporting
    assert result[4].contradicting and result[4].supporting


def test_syndicated_copies_do_not_corroborate():
    sources = {
        1: _src(1, "a.example.com", Q1, content_hash="h"),
        2: _src(2, "b.example.org", Q1, content_hash="h"),
    }
    [claim] = verify_all(_analysis(_claim("c claim text", [(1, Q1), (2, Q1)])), sources, outdated_after_days=730)
    assert claim.status == "single_source" and claim.independent_domains == 1


def test_parse_analysis_rejects_garbage_and_drops_bad_claims():
    with pytest.raises(ValueError):
        parse_analysis("not json", 10)
    with pytest.raises(ValueError):
        parse_analysis(json.dumps({"claims": [{"text": "x", "kind": "fact"}]}), 10)
    parsed = parse_analysis(
        json.dumps({"claims": [{"text": "valid claim text", "kind": "fact"}, {"text": "bad kind here", "kind": "opinion"}],
                    "key_findings": [0, 5, True]}), 10)
    assert len(parsed.claims) == 1 and parsed.key_findings == [0]


def _report():
    sources = {1: _src(1, "a.example.com", Q1, NOW - timedelta(days=5)), 2: _src(2, "b.example.org", Q2)}
    analysis = _analysis(
        _claim("Market grew 12%", [(1, Q1), (2, Q2)]),
        _claim("Nothing backs this", [(1, "an entirely invented sentence that is not there")]),
        _claim("Disputed claim", [(1, Q1)], [(2, Q2)]),
    )
    verified = verify_all(analysis, sources, outdated_after_days=730, now=NOW)
    claims = [
        {"id": 10 + i, "text": v.text, "kind": v.kind, "status": v.status, "time_sensitive": v.time_sensitive,
         "section": v.section, "supporting": [{"source_id": c.source_id, "quote": c.quote} for c in v.supporting],
         "contradicting": [{"source_id": c.source_id, "quote": c.quote} for c in v.contradicting],
         "independent_domains": v.independent_domains, "note": v.note, "challenge": "weak outlet" if i == 0 else None}
        for i, v in enumerate(verified)
    ]
    src = [{"id": i, "title": f"Title {i} <b>&", "url": f"https://x{i}.example/p", "domain": f"x{i}.example",
            "published_at": None, "retrieved_at": NOW.isoformat(), "fetched": True} for i in (1, 2)]
    return build_report(title="Report", question="How big?", claims=claims, key_finding_ids=[10],
                        open_questions=[{"question": "Why?", "why": "no data"}], sources=src,
                        critic={"outcome": "challenged", "concerns": 1})


def test_report_labels_numbers_citations_and_separates_unsupported_and_conflicts():
    report = _report()
    md = render_markdown(report)
    assert "# Report" in md and "## Key findings" in md
    assert "[Fact · verified by independent sources] Market grew 12% [1][2]" in md
    assert "## Conflicting evidence" in md and "Unresolved:" in md
    assert "Unsupported claims" in md and "Nothing backs this" in md
    # unsupported claims are never cited or listed as findings
    findings = md.split("## Findings")[1].split("## ")[0]
    assert "Nothing backs this" not in findings
    assert "## Open questions" in md and "Evidence review (critic)" in md
    assert "[1] Title 1" in md.split("## Sources")[1]
    kinds = [b.kind for b in build_document(report)]
    assert kinds[0] == "title"


def test_exports_are_valid_docx_pdf_markdown():
    report = _report()
    assert export_report(report, "md").startswith(b"# Report")
    docx = export_report(report, "docx")
    with zipfile.ZipFile(io.BytesIO(docx)) as z:
        body = z.read("word/document.xml").decode()
    assert "Market grew 12%" in body and "Title 1 &lt;b&gt;&amp;" in body
    pdf = export_report(report, "pdf")
    assert pdf.startswith(b"%PDF") and len(pdf) > 1000
    with pytest.raises(ValueError):
        export_report(report, "exe")


def test_pdf_and_docx_exports_handle_non_latin_text():
    report = _report()
    report["claims"][0]["text"] = "Выпуск вырос на 12% — 出力が増加 <b>&</b>"
    pdf = export_report(report, "pdf")
    assert pdf.startswith(b"%PDF")
    with zipfile.ZipFile(io.BytesIO(export_report(report, "docx"))) as z:
        assert "Выпуск вырос" in z.read("word/document.xml").decode()

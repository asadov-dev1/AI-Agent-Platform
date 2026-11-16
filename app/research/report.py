"""Structured research report and its document model.

``build_report`` assembles the JSON stored on the research row from
verified claims and the source library. ``build_document`` turns that JSON
into a flat list of blocks (title / heading / paragraph / list item) that
the Markdown, DOCX and PDF exporters render identically. Inline citations
are numbered ``[n]`` in order of first use and resolve to the source list
at the end; a claim's citations are exactly its verified supporting
sources. Facts, estimates and unresolved matters are labelled
explicitly; nothing is cited that is not in the library.
"""
from dataclasses import dataclass
from datetime import datetime, timezone

_STATUS_LABEL = {
    "verified": "verified by independent sources",
    "single_source": "single source",
    "outdated": "possibly outdated",
    "contradicted": "contradicted",
    "unsupported": "unsupported",
}
LIMITATIONS = (
    "Coverage is limited to what the configured web search returned and the platform could read; "
    "paywalled or non-text sources are not covered.",
    "A citation is shown only when its quote was found verbatim in the text retrieved from that source.",
    "Sources count as independent when they come from different registrable domains with different "
    "content; ownership relationships between publishers are not checked.",
    "Estimates are labelled as such and are not facts. Claims marked single source, outdated or "
    "contradicted should not be relied on without further checking.",
)


@dataclass(frozen=True)
class Block:
    kind: str  # title | h1 | h2 | p | li
    text: str


def build_report(
    *,
    title: str,
    question: str,
    claims: list[dict],
    key_finding_ids: list[int],
    open_questions: list[dict],
    sources: list[dict],
    critic: dict,
    parent_id: int | None = None,
) -> dict:
    cited = {
        c["source_id"]
        for claim in claims
        if claim["status"] != "unsupported"
        for c in (*claim["supporting"], *claim["contradicting"])
    }
    by_status: dict[str, int] = {}
    for claim in claims:
        by_status[claim["status"]] = by_status.get(claim["status"], 0) + 1
    return {
        "version": 1,
        "title": title,
        "question": question,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "parent_id": parent_id,
        "key_findings": [i for i in key_finding_ids if any(c["id"] == i for c in claims)],
        "claims": claims,
        "open_questions": open_questions,
        "sources": [s for s in sources if s["id"] in cited],
        "critic": critic,
        "stats": {
            "sources_total": len(sources),
            "sources_cited": len(cited),
            "claims_total": len(claims),
            "claims_by_status": by_status,
        },
        "limitations": list(LIMITATIONS),
    }


def _label(claim: dict) -> str:
    kind = "Estimate" if claim["kind"] == "estimate" else "Fact"
    return f"[{kind} · {_STATUS_LABEL[claim['status']]}]"


class _Numbering:
    def __init__(self) -> None:
        self.order: dict[int, int] = {}

    def cite(self, source_ids: list[int]) -> str:
        marks = []
        for source_id in dict.fromkeys(source_ids):
            marks.append(f"[{self.order.setdefault(source_id, len(self.order) + 1)}]")
        return " " + "".join(marks) if marks else ""


def _claim_line(claim: dict, numbering: _Numbering) -> str:
    text = f"{_label(claim)} {claim['text']}{numbering.cite([c['source_id'] for c in claim['supporting']])}"
    if claim.get("note") and claim["status"] in ("outdated", "single_source"):
        text += f" ({claim['note']})"
    return text


def build_document(report: dict) -> list[Block]:
    claims = {c["id"]: c for c in report["claims"]}
    sources = {s["id"]: s for s in report["sources"]}
    numbering = _Numbering()
    blocks: list[Block] = [Block("title", report["title"])]
    stats = report["stats"]
    blocks.append(Block("p", f"Research question: {report['question']}"))
    blocks.append(
        Block(
            "p",
            f"Generated {report['generated_at'][:10]} from {stats['sources_total']} collected sources "
            f"({stats['sources_cited']} cited).",
        )
    )

    solid = ("verified", "single_source")
    key = [claims[i] for i in report["key_findings"] if i in claims and claims[i]["status"] in solid]
    if key:
        blocks.append(Block("h1", "Key findings"))
        blocks += [Block("li", _claim_line(c, numbering)) for c in key]

    findings = [c for c in report["claims"] if c["status"] in ("verified", "single_source", "outdated")]
    if findings:
        blocks.append(Block("h1", "Findings"))
        sections: dict[str, list[dict]] = {}
        for claim in findings:
            sections.setdefault(claim["section"] or "General", []).append(claim)
        for heading, items in sections.items():
            blocks.append(Block("h2", heading))
            blocks += [Block("li", _claim_line(c, numbering)) for c in items]

    conflicts = [c for c in report["claims"] if c["status"] == "contradicted"]
    if conflicts:
        blocks.append(Block("h1", "Conflicting evidence"))
        for claim in conflicts:
            blocks.append(Block("p", f"Claim: {claim['text']}"))
            for side, label in (("supporting", "Supporting"), ("contradicting", "Contradicting")):
                for cite in claim[side]:
                    quote = cite["quote"].replace("\n", " ")
                    blocks.append(Block("li", f"{label}: “{quote}”{numbering.cite([cite['source_id']])}"))
            blocks.append(Block("li", f"Unresolved: {claim['note']}"))

    unsupported = [c for c in report["claims"] if c["status"] == "unsupported"]
    if unsupported:
        blocks.append(Block("h1", "Unsupported claims (excluded from the findings)"))
        blocks += [Block("li", f"{c['text']} — {c['note']}") for c in unsupported]

    if report["open_questions"]:
        blocks.append(Block("h1", "Open questions"))
        blocks += [
            Block("li", f"{q['question']}" + (f" — {q['why']}" if q.get("why") else ""))
            for q in report["open_questions"]
        ]

    challenged = [c for c in report["claims"] if c.get("challenge")]
    if challenged:
        blocks.append(Block("h1", "Evidence review (critic)"))
        blocks += [Block("li", f"{c['text']} — {c['challenge']}") for c in challenged]

    blocks.append(Block("h1", "Limitations"))
    blocks += [Block("li", item) for item in report["limitations"]]

    blocks.append(Block("h1", "Sources"))
    for source_id, number in sorted(numbering.order.items(), key=lambda kv: kv[1]):
        source = sources.get(source_id)
        if source is None:
            continue
        dated = f"published {source['published_at'][:10]}" if source.get("published_at") else "publication date unknown"
        blocks.append(
            Block(
                "li",
                f"[{number}] {source['title'] or source['domain']} — {source['url']} "
                f"({source['domain']}, {dated}, retrieved {source['retrieved_at'][:10]})",
            )
        )
    extra = stats["sources_total"] - len(numbering.order)
    if extra > 0:
        blocks.append(Block("p", f"{extra} further source(s) were collected but not cited; see the source library."))
    return blocks


def render_markdown(report: dict) -> str:
    out: list[str] = []
    for block in build_document(report):
        if block.kind == "title":
            out.append(f"# {block.text}")
        elif block.kind == "h1":
            out.append(f"## {block.text}")
        elif block.kind == "h2":
            out.append(f"### {block.text}")
        elif block.kind == "li":
            out.append(f"- {block.text}")
        else:
            out.append(block.text)
    # Blank line between blocks except consecutive list items.
    text = ""
    previous = ""
    for line in out:
        is_item = line.startswith("- ")
        text += ("\n" if (is_item and previous.startswith("- ")) else "\n\n" if text else "") + line
        previous = line
    return text + "\n"

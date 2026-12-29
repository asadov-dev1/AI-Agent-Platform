"""Concrete improvement candidates for ``aiagent code``.

The model decides what is worth fixing, but it should not start from a blank
page: this module scans the indexed files for evidence a human reviewer
would also look for -- TODO/FIXME markers, swallowed exceptions, placeholder
code, duplicated definitions, untested modules that many files import, and
files that have grown too large. Every candidate carries the files and lines
it came from, so a plan can cite real code instead of guessing.

This is deliberately cheap and heuristic: candidates are leads to inspect,
not conclusions, and the agent must read the code before changing it.
"""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

MAX_SCAN_FILES = 300
MAX_SCAN_BYTES = 350_000
TODO = re.compile(r"(?:^|[^\w])(TODO|FIXME|HACK|XXX)\b[:\s-]*(.{0,140})", re.IGNORECASE)
SWALLOW = re.compile(r"^[ \t]*except[^\n]*:\s*(?:#[^\n]*)?\n[ \t]*pass\b", re.MULTILINE)
BARE = re.compile(r"^[ \t]*except[ \t]*(?:Exception|BaseException)?[ \t]*:[ \t]*(?:#[^\n]*)?$", re.MULTILINE)
PLACEHOLDER = re.compile(r"\b(NotImplementedError|not implemented yet|placeholder|unimplemented)\b", re.IGNORECASE)
IGNORED_NAMES = {
    "__init__", "main", "run", "get", "post", "put", "patch", "delete", "setup", "teardown", "setUp", "tearDown",
    "toString", "constructor", "render", "test", "hello", "handler", "execute", "call", "index", "load", "save",
}
# Evidence lines go into the model's context, so obvious credentials are
# redacted even though credential-shaped files are never indexed.
SECRET = re.compile(
    r"sk-[A-Za-z0-9_-]{12,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,}|"
    r"(?i:password|passwd|secret|api[_-]?key|token)\s*[:=]\s*\S{6,}"
)
CODE_LANGS = {"python", "typescript", "javascript", "go", "rust", "java", "kotlin", "ruby", "php", "csharp", "c",
              "cpp", "swift"}


def _redact(text: str) -> str:
    return SECRET.sub("[redacted]", text)


def _focus_hit(focus: list[str], text: str) -> int:
    low = text.lower()
    return sum(1 for w in focus if w in low)


def candidates(root: Path, index: object | None, focus: str = "", limit: int = 8) -> list[dict]:
    root = Path(root)
    files = index.files if index is not None else {}
    focus_words = [w for w in re.findall(r"[a-z_][a-z0-9_]{2,}", focus.lower())]

    code = {rel: e for rel, e in files.items() if e.get("lang") in CODE_LANGS}
    # Scan the files the focus points at first, then the rest, under a cap.
    ranked = sorted(code, key=lambda rel: (-_focus_hit(focus_words, rel), rel))
    out: list[dict] = []

    def add(kind: str, title: str, why: str, evidence: list[str], rels: list[str], score: float) -> None:
        score += _focus_hit(focus_words, " ".join([title, why, *evidence, *rels]))
        out.append({"kind": kind, "title": title, "why": why,
                    "evidence": [_redact(e) for e in evidence][:8], "files": rels[:8], "score": score})

    # -- duplicates (same class/function name defined in several files) -------------------
    defs: dict[tuple[str, str], list[tuple[str, int]]] = defaultdict(list)
    for rel, e in code.items():
        if "/migrations/" in rel or "/versions/" in rel or rel.startswith("migrations/"):
            continue  # framework-required one-function-per-file (e.g. alembic revisions)
        for name, kind, line in e.get("symbols", []):
            if kind in ("def", "class", "function", "fn", "func", "method") and name not in IGNORED_NAMES \
                    and not name.startswith(("_", "test_", "Test")) and len(name) > 3:
                defs[(name, "class" if kind == "class" else "function")].append((rel, int(line)))
    # Cap the spread: a name in dozens of files is nearly always a framework
    # convention (page components, route handlers), not copied logic.
    dups = sorted(((k, v) for k, v in defs.items() if 1 < len({r for r, _ in v}) <= 6),
                  key=lambda kv: -len(kv[1]))
    for (name, kind), places in dups[:4]:
        rels = sorted({r for r, _ in places})
        add("duplicate", f"{kind} '{name}' is defined in {len(rels)} files",
            "The same name and shape in several files is usually copied logic or an unclear owner; one shared "
            "implementation is easier to test and fix.",
            [f"{r}:{ln}" for r, ln in places[:6]], rels, 3 + min(4, len(rels)))

    # -- untested hubs ---------------------------------------------------------------------
    if index is not None and hasattr(index, "tests_for"):
        for rel, e in code.items():
            users = len(e.get("used_by") or [])
            if users < 3 or "test" in (e.get("roles") or []):
                continue
            try:
                tests = index.tests_for([rel])
            except Exception:  # noqa: BLE001
                tests = []
            if not tests:
                syms = ", ".join(f"{s[0]}:{s[2]}" for s in (e.get("symbols") or [])[:3])
                add("missing_tests", f"{rel} is imported by {users} modules but has no test",
                    "Highly depended-on code without tests is where regressions are most expensive.",
                    [f"{rel}: {syms or 'no indexed definitions'}"], [rel], 3 + min(4, users / 3))

    # -- file-level signals (bounded read) -------------------------------------------------
    scanned = 0
    for rel in ranked:
        if scanned >= MAX_SCAN_FILES:
            break
        entry = code[rel]
        if entry.get("size", 0) > MAX_SCAN_BYTES:
            continue
        try:
            text = (root / rel).read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        scanned += 1
        lines = text.splitlines()

        todos = list(TODO.finditer(text))
        if todos:
            picked = todos[:4]
            evidence = []
            for m in picked:
                line = text.count("\n", 0, m.start()) + 1
                evidence.append(f"{rel}:{line}: {lines[line - 1].strip()[:150]}")
            add("todo", f"{len(todos)} TODO/FIXME marker(s) in {rel}",
                "Markers recorded by earlier authors point at known gaps; confirm the gap still exists before "
                "acting on it.", evidence, [rel], 2 + min(3, len(todos) / 2))

        bare = [m for m in BARE.finditer(text) if SWALLOW.search(text, m.start(), min(len(text), m.end() + 200))]
        if bare:
            evidence = []
            for m in bare[:4]:
                line = text.count("\n", 0, m.start()) + 1
                evidence.append(f"{rel}:{line}: {lines[line - 1].strip()[:150]}")
            add("error_handling", f"{len(bare)} swallowed exception(s) in {rel}",
                "An empty except hides failures and makes defects look like success; handle, log or re-raise.",
                evidence, [rel], 3 + min(3, len(bare) / 2))

        placeholders = [m for m in PLACEHOLDER.finditer(text) if "test" not in rel]
        if placeholders:
            evidence = []
            for m in placeholders[:3]:
                line = text.count("\n", 0, m.start()) + 1
                evidence.append(f"{rel}:{line}: {lines[line - 1].strip()[:150]}")
            add("unimplemented", f"{len(placeholders)} unimplemented/placeholder path(s) in {rel}",
                "Placeholder paths can return wrong results silently; implementing or refusing explicitly makes "
                "the behaviour trustworthy.", evidence, [rel], 2 + min(3, len(placeholders)))

        if entry.get("lines", 0) > 800 and len(entry.get("symbols") or []) >= 12:
            add("large_file", f"{rel} is {entry['lines']} lines with {len(entry['symbols'])} definitions",
                "Large files are hard to review and change safely; a focused split (by responsibility) makes "
                "tests and ownership clearer.", [f"{rel}: {entry['lines']} lines"], [rel], 2)

    out.sort(key=lambda c: (-c["score"], c["kind"], c["title"]))
    seen: set[str] = set()
    unique = []
    for c in out:
        key = c["title"]
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique[:limit]


def format_candidates(items: list[dict]) -> str:
    if not items:
        return ("No heuristic candidate was found. Read project_map/recall output and inspect the code to find "
                "something concrete; do not invent an improvement.")
    blocks = []
    for i, c in enumerate(items, 1):
        blocks.append(f"{i}. [{c['kind']}] {c['title']}\n   Why it matters: {c['why']}\n   Evidence:\n" +
                      "\n".join(f"     {e}" for e in c["evidence"]))
    return "\n\n".join(blocks)

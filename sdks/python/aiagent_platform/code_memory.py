"""Persistent project knowledge for ``aiagent code``.

Entries have a kind (architecture, decision, convention, success, failure,
command), text, tags and related files. They are stored per project in the
user's config directory (0600), never in the repository, so repository
content can never inject itself as trusted memory. ``.aiagent/memory.md``
in a repository is still read, but only as untrusted project notes.

Retrieval is per task: entries are scored against the task text (term
overlap weighted by rarity, plus file overlap and recency) and only the
best few go into the prompt. Temporary task context (the conversation,
the plan) stays in the session; only what is saved here persists.

Anything that looks like a secret is refused, not stored.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from collections import Counter
from pathlib import Path

from . import config as cli_config

KINDS = ("architecture", "decision", "convention", "success", "failure", "command", "note")
SECRET = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{30,}|xox[abp]-[A-Za-z0-9-]{10,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}|"
    r"(?i:(password|passwd|secret|api[_-]?key|token)\s*[:=]\s*\S{6,}))"
)
MAX_ENTRIES = 2000


def _tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z_][a-z0-9_]{2,}", text.lower()) if w not in _STOP]


_STOP = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "has", "have", "not", "but",
    "you", "your", "into", "when", "then", "than", "use", "used", "using", "all", "any", "can", "should",
    "would", "will", "must", "also", "more", "file", "files", "code",
}


class ProjectMemory:
    def __init__(self, root: Path):
        key = hashlib.sha256(str(root).encode()).hexdigest()[:16]
        self.path = cli_config.config_path().parent / "memory" / f"{key}.json"
        self.root = root
        self.entries: list[dict] = []
        try:
            data = json.loads(self.path.read_text("utf-8"))
            self.entries = data.get("entries", []) if data.get("root") == str(root) else []
        except (OSError, ValueError):
            pass

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"root": str(self.root), "entries": self.entries[-MAX_ENTRIES:]}, fh)
        os.replace(tmp, self.path)

    def add(self, kind: str, text: str, *, files: list[str] | None = None, tags: list[str] | None = None) -> str:
        text = " ".join(str(text).split())[:1500]
        if kind not in KINDS:
            kind = "note"
        if not text:
            raise ValueError("Empty memory")
        if SECRET.search(text):
            raise ValueError("That looks like it contains a secret; memory never stores credentials")
        for e in self.entries:  # same fact again: refresh instead of duplicating
            if e["text"].lower() == text.lower():
                e["at"] = time.time()
                e["uses"] = e.get("uses", 0) + 1
                self._save()
                return e["id"]
        eid = hashlib.sha1(f"{time.time()}{text}".encode()).hexdigest()[:10]
        self.entries.append({"id": eid, "kind": kind, "text": text, "files": (files or [])[:20],
                             "tags": (tags or [])[:10], "at": time.time(), "uses": 0})
        self._save()
        return eid

    def forget(self, eid: str) -> bool:
        before = len(self.entries)
        self.entries = [e for e in self.entries if not e["id"].startswith(eid)]
        if len(self.entries) != before:
            self._save()
            return True
        return False

    def relevant(self, task: str, files: list[str] | None = None, limit: int = 8) -> list[dict]:
        if not self.entries:
            return []
        q = Counter(_tokens(task))
        files = set(files or [])
        df = Counter(t for e in self.entries for t in set(_tokens(e["text"] + " " + " ".join(e["tags"]))))
        n = len(self.entries)
        now = time.time()
        scored = []
        for e in self.entries:
            toks = set(_tokens(e["text"] + " " + " ".join(e["tags"] + e["files"])))
            s = sum(math.log(1 + n / (1 + df[t])) for t in q if t in toks)
            s += 3 * len(files & set(e["files"]))
            if e["kind"] in ("architecture", "convention") and s:
                s += 1
            if e["kind"] == "failure" and s:
                s += 1.5  # known failures are the most valuable thing to remember
            s *= 1 / (1 + (now - e["at"]) / (86400 * 90))  # gentle decay over months
            if s > 0.5:
                scored.append((s, e))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [e for _, e in scored[:limit]]

    def format(self, entries: list[dict]) -> str:
        return "\n".join(f"- [{e['kind']}] {e['text']}" + (f" (files: {', '.join(e['files'][:4])})" if e["files"] else "")
                         for e in entries)

    def listing(self, kind: str | None = None) -> str:
        rows = [e for e in self.entries if not kind or e["kind"] == kind]
        if not rows:
            return "No project memory yet."
        return "\n".join(f"{e['id'][:8]}  {time.strftime('%Y-%m-%d', time.localtime(e['at']))}  {e['kind']:<12} {e['text'][:110]}"
                         for e in rows[-60:])

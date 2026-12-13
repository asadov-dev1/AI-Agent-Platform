"""Local persistence for ``aiagent code`` sessions.

Layout: ``<config dir>/sessions/<account>/<project>/<session id>.json``.
``account`` hashes the base URL and the API key's id (never the key
itself), ``project`` hashes the resolved project root, so sessions of
different users and different projects never mix. Directories are 0700 and
files 0600: a session holds the conversation and the "before" text of every
change (needed for undo after a restart).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config

_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _h(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


@dataclass
class SessionInfo:
    id: str
    title: str
    updated_at: float
    created_at: float
    model: str | None
    messages: int
    changes: int


class SessionStore:
    def __init__(self, root: Path, *, base_url: str, account: str):
        self.dir = config.config_path().parent / "sessions" / _h(f"{base_url}|{account}") / _h(str(root))
        self.root = root

    def _ensure(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        for p in (self.dir, self.dir.parent, self.dir.parent.parent):
            try:
                os.chmod(p, 0o700)
            except OSError:
                pass

    def path(self, session_id: str) -> Path:
        if not _ID.match(session_id):
            raise ValueError(f"Invalid session id: {session_id}")
        return self.dir / f"{session_id}.json"

    def save(self, session_id: str, data: dict[str, Any]) -> None:
        self._ensure()
        data = {**data, "id": session_id, "root": str(self.root), "updated_at": time.time()}
        data.setdefault("created_at", data["updated_at"])
        target = self.path(session_id)
        tmp = target.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, target)  # atomic: a crash never leaves half a session

    def load(self, session_id: str) -> dict[str, Any]:
        p = self.resolve_id(session_id)
        return json.loads(p.read_text("utf-8"))

    def resolve_id(self, prefix: str) -> Path:
        """Exact id, or a unique prefix of one."""
        exact = self.path(prefix)
        if exact.is_file():
            return exact
        matches = [p for p in self.dir.glob(f"{prefix}*.json")] if self.dir.is_dir() else []
        if len(matches) == 1:
            return matches[0]
        raise KeyError(f"No session matches '{prefix}'" if not matches else f"'{prefix}' matches {len(matches)} sessions")

    def list(self) -> list[SessionInfo]:
        out: list[SessionInfo] = []
        if not self.dir.is_dir():
            return out
        for p in self.dir.glob("*.json"):
            try:
                d = json.loads(p.read_text("utf-8"))
            except (OSError, ValueError):
                continue
            out.append(SessionInfo(d.get("id", p.stem), d.get("title") or "(untitled)", d.get("updated_at", 0),
                                   d.get("created_at", 0), d.get("model"),
                                   sum(1 for m in d.get("messages", []) if m.get("role") == "user"),
                                   len(d.get("changes", []))))
        return sorted(out, key=lambda s: s.updated_at, reverse=True)

    def latest(self) -> str | None:
        items = self.list()
        return items[0].id if items else None

    def rename(self, session_id: str, title: str) -> None:
        p = self.resolve_id(session_id)
        d = json.loads(p.read_text("utf-8"))
        d["title"] = title.strip()[:120]
        self.save(d["id"], d)

    def delete(self, session_id: str) -> str:
        p = self.resolve_id(session_id)
        p.unlink()
        return p.stem


def format_sessions(items: list[SessionInfo], current: str | None = None) -> str:
    if not items:
        return "No saved sessions for this project."
    lines = []
    for s in items:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(s.updated_at))
        mark = "*" if s.id == current else " "
        lines.append(f"{mark} {s.id[:12]}  {when}  {s.messages:>3} msg  {s.changes:>3} chg  {s.title[:60]}")
    return "\n".join(lines)

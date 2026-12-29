"""Project index for ``aiagent code``: what the agent knows about a codebase
without rescanning it every time.

For every source file it records size, mtime, language, definitions
(classes, functions, types), imports, and roles detected from the code:
HTTP routes, database models, migrations, tests, CLI entry points, agent
tools, configuration. Imports are resolved to project files, giving a
dependency graph (``imports`` / ``imported_by``).

The index lives in the user's config directory (never in the repository),
keyed by the project root. ``refresh()`` re-parses only files whose size or
mtime changed and drops deleted ones, so it is cheap to call before every
turn. ``context(query)`` ranks files for a task by matches in paths,
symbols, routes and roles, then adds their direct dependency neighbours.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from . import config as cli_config

INDEX_VERSION = 3
MAX_FILE_BYTES = 400_000
MAX_FILES = 30_000
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next", ".mypy_cache",
             ".pytest_cache", ".tox", ".ruff_cache", "target", ".gradle", ".idea", "coverage", ".turbo", "vendor",
             ".release", "htmlcov"}
# Build output and caches with variant names (.next-e2e, .next-build, ...).
SKIP_PREFIXES = (".cache", ".next", ".nuxt", ".output", ".turbo", ".parcel-cache", ".svelte-kit", ".vercel",
                 ".angular", ".expo")
# Never indexed: credential-shaped files (the same idea as the agent's
# read guard). Their names would otherwise leak into prompts even if their
# contents are not stored.
SENSITIVE = ("*.env", ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "*.kdbx",
             "credentials*", "*secret*", ".npmrc", ".pypirc", ".netrc", "*.keystore", "*.jks")
LANG = {".py": "python", ".pyi": "python", ".ts": "typescript", ".tsx": "typescript", ".js": "javascript",
        ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".go": "go", ".rs": "rust", ".java": "java",
        ".kt": "kotlin", ".rb": "ruby", ".php": "php", ".cs": "csharp", ".c": "c", ".h": "c", ".cpp": "cpp",
        ".hpp": "cpp", ".swift": "swift", ".sql": "sql", ".sh": "shell", ".md": "markdown", ".toml": "config",
        ".yaml": "config", ".yml": "config", ".json": "config", ".ini": "config", ".cfg": "config"}
CODE_LANGS = {"python", "typescript", "javascript", "go", "rust", "java", "kotlin", "ruby", "php", "csharp", "c", "cpp", "swift"}

DEF = {
    "python": re.compile(r"^(\s*)(?:async\s+)?(def|class)\s+([A-Za-z_]\w*)", re.MULTILINE),
    "typescript": re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(function\*?|class|interface|type|enum|const)\s+([A-Za-z_$][\w$]*)", re.MULTILINE),
    "go": re.compile(r"^(func|type)\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)", re.MULTILINE),
    "rust": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(fn|struct|enum|trait|impl|mod|type)\s+([A-Za-z_]\w*)", re.MULTILINE),
    "java": re.compile(r"^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:final\s+)?(class|interface|enum|record)\s+([A-Za-z_]\w*)", re.MULTILINE),
}
DEF["javascript"] = DEF["typescript"]
IMPORT = {
    "python": re.compile(r"^\s*(?:from\s+(\.*[\w.]*)\s+import\s+([\w*, ()]+)|import\s+([\w.]+))", re.MULTILINE),
    "typescript": re.compile(r"""(?:import\s[^'"]*?from\s*|import\s*\(|require\s*\(|export\s[^'"]*?from\s*)['"]([^'"]+)['"]"""),
    "go": re.compile(r'^\s*(?:import\s+)?"([\w./-]+)"', re.MULTILINE),
    "rust": re.compile(r"^\s*(?:use|mod)\s+([\w:]+)", re.MULTILINE),
}
IMPORT["javascript"] = IMPORT["typescript"]
ROLES = [
    ("route", re.compile(r"@(?:\w+\.)?(?:get|post|put|patch|delete|route|websocket)\(\s*['\"]([^'\"]*)['\"]|"
                         r"\b(?:app|router)\.(?:get|post|put|patch|delete)\(\s*['\"]([^'\"]+)['\"]")),
    ("model", re.compile(r"^class\s+(\w+)\((?:[\w.]*Base|[\w.]*Model|DeclarativeBase|SQLModel)[^)]*\):", re.MULTILINE)),
    ("table", re.compile(r"__tablename__\s*=\s*['\"](\w+)['\"]")),
    ("migration", re.compile(r"^(?:revision|down_revision)\s*[:=]")),
    ("tool", re.compile(r"\"type\":\s*\"function\"|@tool\b|class\s+\w+Tool\b")),
    ("cli", re.compile(r"argparse\.ArgumentParser|@click\.command|typer\.Typer|if __name__ == ['\"]__main__['\"]")),
    ("celery_task", re.compile(r"@(?:\w+\.)?(?:task|shared_task)\b")),
]


def _index_path(root: Path) -> Path:
    key = hashlib.sha256(str(root).encode()).hexdigest()[:16]
    return cli_config.config_path().parent / "index" / f"{key}.json"


class ProjectIndex:
    def __init__(self, root: Path):
        self.root = root
        self.path = _index_path(root)
        self.files: dict[str, dict[str, Any]] = {}
        self.updated_at = 0.0
        # If the CLI config directory (index, memory, sessions) happens to be
        # inside the project, never index the agent's own files.
        self._excluded: set[Path] = set()
        try:
            cfg = cli_config.config_path().parent.resolve()
            cfg.relative_to(Path(root).resolve())
            self._excluded.add(cfg)
        except (OSError, ValueError):
            pass
        self._load()

    # -- persistence ---------------------------------------------------------------------------
    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            return
        if data.get("version") == INDEX_VERSION and data.get("root") == str(self.root):
            self.files = data.get("files", {})
            self.updated_at = data.get("updated_at", 0.0)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": INDEX_VERSION, "root": str(self.root), "updated_at": self.updated_at,
                                   "files": self.files}), "utf-8")
        os.replace(tmp, self.path)

    # -- scanning ------------------------------------------------------------------------------
    def _walk(self):
        count = 0
        for dirpath, dirnames, filenames in os.walk(self.root):
            kept = []
            for d in sorted(dirnames):
                if d in SKIP_DIRS or d.startswith(SKIP_PREFIXES):
                    continue
                if self._excluded and Path(dirpath, d).resolve() in self._excluded:
                    continue
                kept.append(d)
            dirnames[:] = kept
            for name in filenames:
                low = name.lower()
                if any(fnmatch.fnmatch(low, pat) for pat in SENSITIVE):
                    continue
                p = Path(dirpath) / name
                if p.suffix.lower() in LANG or name in ("Dockerfile", "Makefile", "package.json", "pyproject.toml"):
                    yield p
                    count += 1
                    if count >= MAX_FILES:
                        return

    def refresh(self) -> dict[str, int]:
        """Re-parse changed files only. Returns counts of added/updated/removed."""
        seen: set[str] = set()
        stats = Counter()
        for p in self._walk():
            rel = p.relative_to(self.root).as_posix()
            seen.add(rel)
            try:
                st = p.stat()
            except OSError:
                continue
            old = self.files.get(rel)
            if old and old["mtime"] == st.st_mtime and old["size"] == st.st_size:
                continue
            self.files[rel] = self._parse(p, rel, st)
            stats["updated" if old else "added"] += 1
        for rel in [r for r in self.files if r not in seen]:
            del self.files[rel]
            stats["removed"] += 1
        if stats or not self.updated_at:
            self._link()
            self.updated_at = time.time()
            self.save()
        return dict(stats)

    def touch(self, rels: list[str]) -> None:
        """Re-parse specific files now (after the agent changed them)."""
        changed = False
        for rel in rels:
            p = self.root / rel
            if p.is_file():
                self.files[rel] = self._parse(p, rel, p.stat())
            else:
                self.files.pop(rel, None)
            changed = True
        if changed:
            self._link()
            self.save()

    def _parse(self, p: Path, rel: str, st: os.stat_result) -> dict[str, Any]:
        lang = LANG.get(p.suffix.lower(), "config")
        entry: dict[str, Any] = {"mtime": st.st_mtime, "size": st.st_size, "lang": lang, "symbols": [], "imports": [],
                                 "roles": [], "routes": [], "lines": 0}
        if st.st_size > MAX_FILE_BYTES:
            return entry
        try:
            text = p.read_text("utf-8")
        except (UnicodeDecodeError, OSError):
            return entry
        entry["lines"] = text.count("\n") + 1
        rx = DEF.get(lang)
        if rx:
            for m in rx.finditer(text):
                groups = [g for g in m.groups() if g is not None]
                if lang == "python":
                    indent, kind, name = m.group(1), m.group(2), m.group(3)
                    if len(indent) > 4:
                        continue  # nested helpers are noise
                    entry["symbols"].append([name, kind if not indent else "method", text.count("\n", 0, m.start()) + 1])
                else:
                    entry["symbols"].append([groups[-1], groups[-2] if len(groups) > 1 else "def", text.count("\n", 0, m.start()) + 1])
            entry["symbols"] = entry["symbols"][:300]
        irx = IMPORT.get(lang)
        if irx:
            mods = []
            for m in irx.finditer(text):
                if lang == "python":
                    if m.group(1) is not None:
                        base = m.group(1)
                        mods.append(base)
                        names = [n.strip() for n in m.group(2).replace("(", "").replace(")", "").split(",")]
                        mods.extend(f"{base}.{n}" if not base.endswith(".") else base + n for n in names if n and n != "*")
                    else:
                        mods.append(m.group(3))
                else:
                    mods.append(m.group(1))
            entry["imports"] = sorted(set(mods))[:200]
        for role, rrx in ROLES:
            hits = rrx.findall(text)
            if hits:
                entry["roles"].append(role)
                if role == "route":
                    entry["routes"] = sorted({(h if isinstance(h, str) else next((x for x in h if x), "")) for h in hits})[:50]
        low = rel.lower()
        if re.search(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$", low):
            entry["roles"].append("test")
        if "/versions/" in low and lang == "python" and "migration" not in entry["roles"] and "alembic" in low:
            entry["roles"].append("migration")
        if lang == "config" or p.name in ("Dockerfile", "Makefile"):
            entry["roles"].append("config")
        return entry

    def _module_map(self) -> dict[str, str]:
        mods: dict[str, str] = {}
        for rel, e in self.files.items():
            if e["lang"] == "python":
                mod = rel[:-3].replace("/", ".")
                mod = mod.removesuffix(".__init__")
                mods[mod] = rel
                # also without a leading source dir ("src.pkg.x" -> "pkg.x")
                parts = mod.split(".")
                for i in range(1, min(3, len(parts))):
                    mods.setdefault(".".join(parts[i:]), rel)
        return mods

    def _resolve(self, rel: str, imp: str, lang: str, mods: dict[str, str]) -> str | None:
        if lang == "python":
            if imp.startswith("."):
                depth = len(imp) - len(imp.lstrip("."))
                base = Path(rel).parent
                for _ in range(depth - 1):
                    base = base.parent
                imp = ".".join([*base.as_posix().split("/"), imp.lstrip(".")]).strip(".")
            while imp:
                if imp in mods:
                    return mods[imp]
                imp = imp.rpartition(".")[0]
            return None
        if lang in ("typescript", "javascript") and imp.startswith("."):
            base = (Path(rel).parent / imp).as_posix()
            norm = os.path.normpath(base).replace("\\", "/")
            for cand in (norm, *(norm + ext for ext in (".ts", ".tsx", ".js", ".jsx", ".mjs")),
                         *(f"{norm}/index{ext}" for ext in (".ts", ".tsx", ".js"))):
                if cand in self.files:
                    return cand
        if lang in ("typescript", "javascript") and imp.startswith("@/"):
            for prefix in ("src/", "frontend/src/", ""):
                for ext in (".ts", ".tsx", ".js", "/index.ts", "/index.tsx"):
                    cand = prefix + imp[2:] + ext
                    if cand in self.files:
                        return cand
        return None

    def _link(self) -> None:
        mods = self._module_map()
        rev: dict[str, set[str]] = defaultdict(set)
        for rel, e in self.files.items():
            deps = set()
            for imp in e.get("imports", []):
                target = self._resolve(rel, imp, e["lang"], mods)
                if target and target != rel:
                    deps.add(target)
            e["deps"] = sorted(deps)
            for d in deps:
                rev[d].add(rel)
        for rel, e in self.files.items():
            e["used_by"] = sorted(rev.get(rel, ()))[:100]

    # -- queries -------------------------------------------------------------------------------
    def summary(self, max_dirs: int = 25) -> str:
        if not self.files:
            return "(index empty)"
        langs = Counter(e["lang"] for e in self.files.values() if e["lang"] in CODE_LANGS)
        roles = Counter(r for e in self.files.values() for r in e["roles"])
        dirs = Counter()
        for rel, e in self.files.items():
            if e["lang"] in CODE_LANGS:
                parts = rel.split("/")
                dirs["/".join(parts[:2]) if len(parts) > 2 else parts[0] if len(parts) > 1 else "."] += 1
        hubs = sorted(((len(e.get("used_by", [])), rel) for rel, e in self.files.items()), reverse=True)[:12]
        lines = [f"{len(self.files)} files indexed; languages: " + ", ".join(f"{k} {v}" for k, v in langs.most_common(6)),
                 "roles: " + ", ".join(f"{k} {v}" for k, v in roles.most_common()),
                 "main directories (code files): " + ", ".join(f"{d} ({n})" for d, n in dirs.most_common(max_dirs)),
                 "most depended-on modules: " + ", ".join(f"{r} ({n})" for n, r in hubs if n)]
        return "\n".join(lines)

    def describe(self, rel: str) -> str:
        e = self.files.get(rel)
        if e is None:
            return f"{rel} is not indexed"
        syms = ", ".join(f"{s[0]}:{s[2]}" for s in e["symbols"][:40])
        return (f"{rel} [{e['lang']}, {e['lines']} lines{', ' + ', '.join(e['roles']) if e['roles'] else ''}]\n"
                + (f"  routes: {', '.join(e['routes'][:15])}\n" if e.get("routes") else "")
                + (f"  defines: {syms}\n" if syms else "")
                + (f"  imports: {', '.join(e.get('deps', [])[:15])}\n" if e.get("deps") else "")
                + (f"  used by: {', '.join(e.get('used_by', [])[:15])}" if e.get("used_by") else "")).rstrip()

    def by_role(self, role: str) -> list[str]:
        return sorted(r for r, e in self.files.items() if role in e["roles"])

    def rank(self, query: str, limit: int = 12) -> list[str]:
        """File paths ranked for a task by path, symbol, route and role matches."""
        words = [w.lower() for w in re.findall(r"[A-Za-z_][\w]{2,}", query or "")]
        if not words:
            return []
        scores: Counter = Counter()
        for rel, e in self.files.items():
            low = rel.lower()
            syms = " ".join(s[0].lower() for s in e["symbols"])
            routes = " ".join(e.get("routes", [])).lower()
            for w in set(words):
                if w in low:
                    scores[rel] += 5
                if w in syms:
                    scores[rel] += 2 + min(3, syms.count(w))
                if w in routes:
                    scores[rel] += 3
                if w in e["roles"]:
                    scores[rel] += 2
            if scores[rel] and "test" in e["roles"] and "test" not in words:
                scores[rel] *= 0.5
        return [r for r, _ in scores.most_common(limit)]

    def definitions(self, name: str, limit: int = 20) -> list[tuple[str, int, str]]:
        """Where a symbol is defined, from the index (fast, no file scan)."""
        out = []
        for rel, e in self.files.items():
            for sym, kind, line in e.get("symbols", []):
                if sym == name:
                    out.append((rel, int(line), str(kind)))
                    if len(out) >= limit:
                        return out
        return out

    def stats(self) -> dict[str, int]:
        roles = Counter(r for e in self.files.values() for r in e["roles"])
        return {"files": len(self.files), "code": sum(1 for e in self.files.values() if e["lang"] in CODE_LANGS),
                "tests": roles.get("test", 0), "routes": roles.get("route", 0), "symbols":
                sum(len(e.get("symbols", [])) for e in self.files.values())}

    def related(self, rel: str) -> list[str]:
        e = self.files.get(rel, {})
        return [*e.get("deps", []), *e.get("used_by", [])]

    def tests_for(self, rels: list[str]) -> list[str]:
        """Test files that import the given files (directly or one hop) or are named after them."""
        targets = set(rels)
        one_hop = targets | {u for r in rels for u in self.files.get(r, {}).get("used_by", [])}
        out = set()
        for rel, e in self.files.items():
            if "test" not in e["roles"]:
                continue
            if targets & set(e.get("deps", [])) or one_hop & set(e.get("deps", [])):
                out.add(rel)
            else:
                for t in rels:
                    stem = Path(t).stem
                    if len(stem) > 3 and stem in Path(rel).stem:
                        out.add(rel)
        return sorted(out)

    def context(self, query: str, limit: int = 12) -> str:
        top = self.rank(query, limit)
        if not top:
            return ("No indexed file matches; " + self.summary()) if query.strip() else self.summary()
        neighbours = []
        for r in top[:5]:
            for n in self.related(r)[:4]:
                if n not in top and n not in neighbours:
                    neighbours.append(n)
        out = ["Most relevant files:"] + [self.describe(r) for r in top]
        if neighbours:
            out.append("Directly connected: " + ", ".join(neighbours[:12]))
        return "\n".join(out)

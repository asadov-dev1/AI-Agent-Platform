"""A deterministic summary of how a repository is built.

Derived from the index (languages, import graph) and a few manifest files;
nothing is guessed by a model, so it can be trusted as context and is
cheap to recompute on every index run.
"""
import json
import re
from pathlib import PurePosixPath

_ENTRY_NAMES = {
    "main.py", "app.py", "manage.py", "wsgi.py", "asgi.py", "__main__.py", "server.py", "cli.py",
    "index.js", "index.ts", "main.ts", "main.js", "server.js", "app.js", "main.go", "Main.java",
}
_MANIFESTS = ("requirements.txt", "pyproject.toml", "package.json", "go.mod", "Cargo.toml", "Dockerfile", "docker-compose.yml", "Makefile")
_TEST_DIR_RE = re.compile(r"(^|/)(tests?|__tests__|spec)(/|$)")


def _py_requirements(text: str) -> list[str]:
    names = []
    for line in text.splitlines():
        line = line.split("#")[0].strip()
        if line and not line.startswith(("-", "git+", "http")):
            names.append(re.split(r"[<>=!~\[; ]", line, 1)[0])
    return names


def _package_json(text: str) -> tuple[list[str], dict]:
    try:
        data = json.loads(text)
    except ValueError:
        return [], {}
    deps = sorted({*(data.get("dependencies") or {}), *(data.get("devDependencies") or {})})
    scripts = {k: str(v)[:100] for k, v in list((data.get("scripts") or {}).items())[:8]}
    return deps, scripts


def build_architecture(
    paths: list[str],
    language_stats: list[tuple[str | None, int, int]],
    hubs: list[tuple[str, int]],
    manifest_text: dict[str, str],
    symbol_count: int,
) -> dict:
    top: dict[str, int] = {}
    for path in paths:
        head = path.split("/")[0] if "/" in path else "(root)"
        top[head] = top.get(head, 0) + 1
    entry_points = sorted(p for p in paths if PurePosixPath(p).name in _ENTRY_NAMES and p.count("/") <= 3)[:12]
    test_files = [p for p in paths if _TEST_DIR_RE.search(p) or PurePosixPath(p).name.startswith("test_")]
    deps: list[str] = []
    scripts: dict = {}
    for name, text in manifest_text.items():
        base = PurePosixPath(name).name
        if base == "requirements.txt":
            deps += _py_requirements(text)
        elif base == "package.json":
            more, scripts = _package_json(text)
            deps += more
    return {
        "files": len(paths),
        "symbols": symbol_count,
        "languages": [{"language": l or "other", "files": f, "lines": n} for l, f, n in language_stats if l][:8],
        "top_level": [{"path": k, "files": v} for k, v in sorted(top.items(), key=lambda kv: -kv[1])[:12]],
        "entry_points": entry_points,
        "manifests": sorted(p for p in paths if PurePosixPath(p).name in _MANIFESTS and p.count("/") <= 2)[:12],
        "dependencies": sorted(set(deps))[:60],
        "scripts": scripts,
        "central_modules": [{"path": p, "imported_by": n} for p, n in hubs[:10]],
        "tests": {"files": len(test_files), "dirs": sorted({str(PurePosixPath(p).parent) for p in test_files})[:8]},
    }


def render_architecture(arch: dict, limit: int = 1800) -> str:
    """Compact plain text for prompts and memory."""
    lines = [
        f"{arch.get('files', 0)} files, {arch.get('symbols', 0)} symbols. Languages: "
        + ", ".join(f"{l['language']} ({l['lines']} lines)" for l in arch.get("languages", [])),
        "Top-level: " + ", ".join(f"{t['path']}/ ({t['files']})" for t in arch.get("top_level", [])),
    ]
    if arch.get("entry_points"):
        lines.append("Entry points: " + ", ".join(arch["entry_points"]))
    if arch.get("central_modules"):
        lines.append("Most imported internal modules: " + ", ".join(
            f"{m['path']} ({m['imported_by']})" for m in arch["central_modules"][:6]))
    if arch.get("dependencies"):
        lines.append("Dependencies: " + ", ".join(arch["dependencies"][:25]))
    tests = arch.get("tests") or {}
    if tests.get("files"):
        lines.append(f"Tests: {tests['files']} files in " + ", ".join(tests.get("dirs", [])[:4]))
    if arch.get("scripts"):
        lines.append("npm scripts: " + ", ".join(f"{k}={v}" for k, v in list(arch["scripts"].items())[:5]))
    return "\n".join(lines)[:limit]

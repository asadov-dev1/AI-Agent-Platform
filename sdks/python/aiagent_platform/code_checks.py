"""Focused checks for ``aiagent code``: the smallest real verification of a
change, discovered from the project itself.

Given the files a change touched and the project index, ``detect()`` returns
at most a few commands that actually apply: a Python syntax parse, the tests
that import the changed modules (from the index), ruff/mypy when the project
has them, eslint/tsc for JavaScript/TypeScript, ``go test``/``go vet`` or
``cargo check``. Nothing is run here -- the agent shows each command and the
user approves it -- and no check is invented for a toolchain the project
does not have. ``exit_code()`` reads the result of ``Shell.run`` so a check is
only reported as passed when it really exited 0.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

MAX_FILES = 20
TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*\.py$|_test\.(py|go)$|"
                       r"\.(test|spec)\.[cm]?[jt]sx?$")
PY = (".py", ".pyi")
JS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")


@dataclass(frozen=True)
class Check:
    name: str
    kind: str  # tests | lint | types | syntax
    command: str
    why: str


def exit_code(result: str) -> int | None:
    """The exit code from ``Shell.run``'s result ("exit code 0\n..."), if any."""
    m = re.match(r"exit code (-?\d+)", result or "")
    return int(m.group(1)) if m else None


def _join(argv: Iterable[str]) -> str:
    argv = [str(a) for a in argv]
    # Shell commands, so quote for the shell that will run them.
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def python_exe(root: Path) -> str:
    for rel in (".venv/bin/python", "venv/bin/python", ".venv/Scripts/python.exe", "venv/Scripts/python.exe"):
        p = root / rel
        if p.is_file():
            # Keep the venv path (not its resolved symlink): the venv's own
            # site-packages are what the project's tools live in.
            return os.path.abspath(p)
    return os.path.abspath(sys.executable)


@lru_cache(maxsize=64)
def _can_import(python: str, module: str) -> bool:
    try:
        proc = subprocess.run([python, "-c", f"import {module}"], capture_output=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _node_tool(root: Path, name: str) -> str | None:
    for rel in (f"node_modules/.bin/{name}", f"node_modules/.bin/{name}.cmd"):
        p = root / rel
        if p.is_file():
            return str(p)
    return None


def node_dir(root: Path, path: str) -> Path:
    """The nearest directory (at or below the root) with a ``package.json``.

    In a monorepo the workspace root is often not the Node project: the
    frontend has its own package.json, lockfile and node_modules. Running
    eslint/tsc/npm from the root would find no tool (so no check at all) or
    the wrong tsconfig, so use the nearest project directory."""
    start = (root / path).parent
    for directory in (start, *start.parents):
        if (directory / "package.json").is_file():
            return directory
        if directory == root:
            break
    return root


def _vitest_excludes_specs(base: Path) -> bool:
    """True when the project's Vitest config excludes ``*.spec.*`` files.

    ``*.spec.ts`` is a Playwright e2e spec in many projects; passing one to
    ``vitest`` makes it exit non-zero ("no test files found") before running
    anything, the JavaScript counterpart of feeding JS tests to pytest."""
    for name in ("vitest.config.ts", "vitest.config.js", "vitest.config.mjs", "vitest.config.mts",
                 "vite.config.ts", "vite.config.js", "vite.config.mjs"):
        try:
            text = (base / name).read_text("utf-8")
        except OSError:
            continue
        if "exclude" in text and "*.spec" in text:
            return True
    return False


def _package_json(root: Path) -> dict:
    try:
        data = json.loads((root / "package.json").read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _package_manager(root: Path) -> str:
    for lock, pm in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun")):
        if (root / lock).is_file():
            return pm
    return "npm"


def _mypy_configured(root: Path) -> bool:
    if (root / "mypy.ini").is_file() or (root / ".mypy.ini").is_file():
        return True
    try:
        return "[tool.mypy]" in (root / "pyproject.toml").read_text("utf-8")
    except OSError:
        return False


def is_test_file(rel: str) -> bool:
    return bool(TEST_FILE.search(rel.replace("\\", "/")))


def _has_pytest_config(directory: Path) -> bool:
    if (directory / "pytest.ini").is_file():
        return True
    for name in ("pyproject.toml", "setup.cfg", "tox.ini"):
        try:
            text = (directory / name).read_text("utf-8")
        except OSError:
            continue
        if "[tool.pytest" in text or "[tool:pytest]" in text:
            return True
    return False


def pytest_dir(root: Path, test: str) -> Path:
    """The directory pytest must run from so the test's own config applies.

    In a monorepo the workspace root is often not the Python project: its
    pyproject.toml (with ``pythonpath``) or pytest.ini lives below it. Running
    pytest from the workspace root then fails at collection with import errors
    instead of running the tests, so use the nearest directory that configures
    pytest (never above the workspace root)."""
    start = (root / test).parent
    for directory in (start, *start.parents):
        if _has_pytest_config(directory):
            return directory
        if directory == root:
            break
    return root


def _in_dir(directory: Path, command: str) -> str:
    if os.name == "nt":
        return f'cd /d "{directory}" && {command}'
    return f"cd {shlex.quote(str(directory))} && {command}"


def detect(root: Path, index: object | None, paths: Iterable[str] | None, kinds: Iterable[str] | None = None,
           max_checks: int = 5) -> list[Check]:
    root = Path(root)
    root_abs = root.resolve()
    rels: list[str] = []
    for p in paths or []:
        pp = Path(str(p))
        if pp.is_absolute():
            try:
                rel = pp.resolve().relative_to(root_abs).as_posix()
            except ValueError:
                continue  # outside the project: never checked from here
        else:
            rel = pp.as_posix()
            rel = rel.removeprefix("./")
            if rel == ".." or rel.startswith("../"):
                continue
        if rel and rel not in rels:
            rels.append(rel)
    wanted = set(kinds or ())

    def want(kind: str) -> bool:
        return not wanted or kind in wanted

    checks: list[Check] = []
    # A file may have been deleted by the change: its tests still matter, but
    # parsing or linting a path that no longer exists would only produce noise.
    existing = [p for p in rels if (root / p).is_file()]
    py = [p for p in existing if p.endswith(PY)]
    if py and want("syntax"):
        py_exe = python_exe(root)
        parse = ("import ast,pathlib,sys;"
                 "[ast.parse(pathlib.Path(f).read_text(encoding='utf-8'), filename=f) for f in sys.argv[1:]]")
        checks.append(Check("syntax", "syntax", _join([py_exe, "-c", parse, *py[:MAX_FILES]]),
                            "parse the changed Python files (no bytecode written)"))

    if py:
        py_exe = python_exe(root)
        tests = [p for p in py if is_test_file(p)]
        if index is not None:
            try:
                extra = index.tests_for(rels)  # includes tests of deleted modules
            except Exception:  # noqa: BLE001 - an unfinished index must not block checks
                extra = []
            # Only Python tests can be collected by pytest: the index also maps
            # same-named JavaScript tests, and passing those makes pytest exit 4
            # ("not found") before running anything.
            tests += [t for t in extra if t.endswith(PY) and t not in tests]
        if tests and want("tests") and _can_import(py_exe, "pytest"):
            # Group by the directory whose pytest config applies: paths are
            # relative to it, and pytest runs from there.
            groups: dict[Path, list[str]] = {}
            for t in tests[:12]:
                groups.setdefault(pytest_dir(root, t), []).append(t)
            for base, group in groups.items():
                rel_tests = [os.path.relpath(root / t, base).replace(os.sep, "/") for t in group]
                command = _join([py_exe, "-m", "pytest", "-q", *rel_tests])
                if base != root:
                    command = _in_dir(base, command)
                checks.append(Check("pytest", "tests", command,
                                    "run the tests that cover the changed modules"))
        if want("lint") and _can_import(py_exe, "ruff"):
            checks.append(Check("ruff", "lint", _join([py_exe, "-m", "ruff", "check", *py[:MAX_FILES]]),
                                "lint the changed Python files"))
        if want("types") and _mypy_configured(root) and _can_import(py_exe, "mypy"):
            checks.append(Check("mypy", "types", _join([py_exe, "-m", "mypy", *py[:10]]),
                                "type-check the changed Python files with the project's mypy config"))

    js = [p for p in existing if p.endswith(JS)]
    if js:
        # Group the changed files by the Node project they belong to (the
        # workspace root in a single-package repository, frontend/ in a
        # monorepo): tools, tsconfig and the test script live there.
        related: list[str] = []
        if index is not None:
            try:
                related = [t for t in index.tests_for(js) if t.endswith(JS)]
            except Exception:  # noqa: BLE001 - an unfinished index must not block checks
                related = []
        groups: dict[Path, dict[str, list[str]]] = {}
        for p in js:
            groups.setdefault(node_dir(root, p), {}).setdefault("changed", []).append(p)
        for t in related:
            groups.setdefault(node_dir(root, t), {}).setdefault("tests", []).append(t)
        for base, group in groups.items():
            changed = group.get("changed", [])
            rel_changed = [os.path.relpath(root / p, base).replace(os.sep, "/") for p in changed]
            eslint = _node_tool(base, "eslint")
            if eslint and rel_changed and want("lint"):
                command = _join([eslint, *rel_changed[:MAX_FILES]])
                checks.append(Check("eslint", "lint", _in_dir(base, command) if base != root else command,
                                    "lint the changed files"))
            tsc = _node_tool(base, "tsc")
            if tsc and (base / "tsconfig.json").is_file() and any(
                    p.endswith((".ts", ".tsx")) for p in changed) and want("types"):
                command = _join([tsc, "--noEmit"])
                checks.append(Check("tsc", "types", _in_dir(base, command) if base != root else command,
                                    "type-check the project with tsc"))
            tests = [p for p in changed if is_test_file(p)] + group.get("tests", [])
            tests = list(dict.fromkeys(tests))
            scripts = _package_json(base).get("scripts") or {}
            test_script = str(scripts.get("test") or "")
            if "vitest" in test_script and _vitest_excludes_specs(base):
                tests = [t for t in tests if not re.search(r"\.spec\.[cm]?[jt]sx?$", t)]
            if tests and test_script and "no test specified" not in test_script and want("tests"):
                rel_tests = [os.path.relpath(root / t, base).replace(os.sep, "/") for t in tests[:12]]
                command = _join([_package_manager(base), "test", "--", *rel_tests])
                checks.append(Check("js tests", "tests", _in_dir(base, command) if base != root else command,
                                    "run the test script on the tests that cover the changed files"))

    go_files = [p for p in existing if p.endswith(".go")]
    if go_files and (root / "go.mod").is_file() and shutil.which("go"):
        dirs = sorted({os.path.dirname(p) or "." for p in go_files})
        if any(any(_go_test(d)) for d in dirs) and want("tests"):
            checks.append(Check("go test", "tests", _join(["go", "test", *dirs[:10]]),
                                "test the changed Go packages"))
        if want("lint"):
            checks.append(Check("go vet", "lint", _join(["go", "vet", *dirs[:10]]), "vet the changed Go packages"))

    rs_files = [p for p in existing if p.endswith(".rs")]
    if rs_files and (root / "Cargo.toml").is_file() and shutil.which("cargo") and want("types"):
        checks.append(Check("cargo check", "types", _join(["cargo", "check", "--quiet"]), "compile-check the crate"))

    seen: set[str] = set()
    unique = []
    for c in checks:
        if c.command not in seen:
            seen.add(c.command)
            unique.append(c)
    return unique[:max_checks]


def _go_test(directory: str) -> list[str]:
    try:
        return [n for n in os.listdir(directory) if n.endswith("_test.go")]
    except OSError:
        return []


def format_checks(checks: list[Check]) -> str:
    if not checks:
        return ("No focused check was detected for these files (no matching test tool, linter or type checker). "
                "Say so instead of claiming a check passed.")
    return "\n".join(f"- {c.name} ({c.kind}): {c.command}\n  {c.why}" for c in checks)

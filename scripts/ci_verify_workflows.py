#!/usr/bin/env python3
"""Offline static verification of every GitHub Actions workflow.

    python scripts/ci_verify_workflows.py

Exit 0 only if every check passes. This complements actionlint (expression and
shell syntax; run it in a container, see docs) with the repository-specific
facts a linter cannot know, all checked against the working tree and the git
index (hosted runners check out the INDEX modes, not this machine's file modes):

  * every workflow parses and has jobs; ``needs`` name real jobs, no cycles
  * ``uses:`` is owner/repo@ref (never a branch) or an existing local workflow;
    a local reusable workflow declares ``workflow_call``
  * ``working-directory`` and ``cache-dependency-path`` exist; ``cache: npm|pip``
    has a lock/requirements file
  * every ``scripts/…``, ``extension/…``, ``deploy/…`` path in a ``run:`` exists,
    and scripts executed directly are executable IN THE GIT INDEX
  * ``npm ci`` has a package-lock.json, ``npm run X`` / ``npm test`` exist in the
    package.json of the directory they run in
  * ``python -m pytest`` / ``python scripts/x.py`` targets exist; compose files,
    lock files and ``.env.example`` exist
  * ``matrix.<key> == 'v'`` comparisons name values that are in the matrix
  * artifact upload paths are produced by something in the repository
  * ``!``-prefixed commands (which GitHub's default ``bash -e`` does NOT turn
    into a failure) and unguarded pipelines are rejected
Hosted-runner-only facts (action downloads, service containers, runner images)
cannot be proven here and are listed in RELEASE_READINESS_REPORT.md.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
PATH_RE = re.compile(r"(?<![\w./-])((?:scripts|extension|deploy|frontend|sdks|clients|tests|migration_tests)/[\w./*-]+)")
FLOATING = {"main", "master", "HEAD", "latest"}

errors: list[str] = []
notes: list[str] = []


def err(where: str, msg: str) -> None:
    errors.append(f"{where}: {msg}")


def git_modes() -> dict[str, str]:
    out = subprocess.run(["git", "ls-files", "-s"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return {line.split("\t", 1)[1]: line.split()[0] for line in out.splitlines()}


def steps_of(job: dict) -> list[dict]:
    return job.get("steps", []) or []


def effective_dir(job: dict, step: dict, prefix_cd: str | None = None) -> str:
    base = (job.get("defaults", {}).get("run", {}) or {}).get("working-directory", ".")
    wd = step.get("working-directory", base)
    return str(Path(wd) / prefix_cd) if prefix_cd else wd


def check_run(where: str, job: dict, step: dict, modes: dict[str, str]) -> None:
    script = step["run"]
    if not isinstance(script, str):
        return err(where, "run is not a string")
    lines = [ln.strip() for ln in script.splitlines()]
    shell = step.get("shell", "")
    for ln in lines:
        if ln.startswith("! ") and "pipefail" not in script:
            err(where, f"`{ln[:60]}` does not fail the step under GitHub's default `bash -e` (use `if cmd; then exit 1; fi`)")
    if "|" in script and re.search(r"\|\s*tee\b", script) and "pipefail" not in script and "pipefail" not in shell:
        err(where, "a pipeline into tee masks the first command's failure; add `set -o pipefail`")
    cwd = effective_dir(job, step)
    # `cd X && ...` changes the directory for the commands that follow on the same line
    for ln in lines:
        m = re.search(r"(?:^|&&\s*)\(?\s*cd\s+(\S+)\s*&&\s*(.*)", ln)
        rel, rest = (m.group(1), m.group(2)) if m else (None, ln)
        d = effective_dir(job, step, rel)
        if rel and not (ROOT / d).is_dir():
            err(where, f"cd target {d} does not exist")
        if re.search(r"\bnpm ci\b", rest):
            if not (ROOT / d / "package-lock.json").exists():
                err(where, f"`npm ci` in {d} but there is no package-lock.json")
        for sc in re.findall(r"\bnpm run ([\w:.-]+)", rest):
            pj = ROOT / d / "package.json"
            if not pj.exists() or sc not in json.loads(pj.read_text()).get("scripts", {}):
                err(where, f"`npm run {sc}` is not a script of {d}/package.json")
        if re.search(r"\bnpm test\b", rest):
            pj = ROOT / d / "package.json"
            if not pj.exists() or "test" not in json.loads(pj.read_text()).get("scripts", {}):
                err(where, f"`npm test` but {d}/package.json has no test script")
        for target in re.findall(r"\bpython -m pytest ([\w./ -]+?)(?: -|$)", rest):
            for p in target.split():
                if not (ROOT / p).exists():
                    err(where, f"pytest target {p} does not exist")
        for py in re.findall(r"\bpython (scripts/[\w./-]+\.py|extension/[\w./-]+\.py)", rest):
            if not (ROOT / py).exists():
                err(where, f"{py} does not exist")
        for f in re.findall(r"-f (docker-compose[\w.-]*\.yml)", rest):
            if not (ROOT / f).exists():
                err(where, f"compose file {f} does not exist")
    for m in PATH_RE.finditer(script):
        p = m.group(1).rstrip(".,;:)\"'")
        if "*" in p:
            if not list(ROOT.glob(p)):
                err(where, f"glob {p} matches nothing")
            continue
        if not (ROOT / p).exists():
            err(where, f"referenced path {p} does not exist")
            continue
        # executed directly (not through an interpreter) => must be executable in the index
        direct = re.search(r"(?:^|[\s;&|(])" + re.escape(p) + r"(?:\s|$)", script)
        interp = re.search(r"(?:bash|sh|python3?|node)(?: -\w+)* " + re.escape(p), script)
        if p.endswith((".sh",)) and direct and not interp and modes.get(p) != "100755":
            err(where, f"{p} is run directly but is not executable in the git index (mode {modes.get(p)})")
    for lock in re.findall(r"(requirements[\w.-]*\.(?:lock|txt))", script):
        if not (ROOT / lock).exists():
            err(where, f"{lock} does not exist")
    for ex in re.findall(r"cp (\.env\.example) ", script):
        if not (ROOT / ex).exists():
            err(where, f"{ex} does not exist")
    for m in re.finditer(r"docker build [^\n]*? (deploy/[\w/]+|\.)$", script, re.M):
        ctx = m.group(1)
        if ctx != "." and not (ROOT / ctx / "Dockerfile").exists():
            err(where, f"docker build context {ctx} has no Dockerfile")


def produced(path_pattern: str) -> bool:
    """Is the artifact path plausibly created by something in the repository?"""
    # Playwright writes <dir of its config>/test-results unless outputDir says otherwise.
    pw = path_pattern.rstrip("/")
    if pw.endswith("/test-results") and list((ROOT / pw.rsplit("/", 1)[0]).glob("playwright.config.*")):
        cfg = "".join(c.read_text() for c in (ROOT / pw.rsplit("/", 1)[0]).glob("playwright.config.*"))
        if "outputDir" not in cfg:
            return True
    base = path_pattern.split("*")[0].rstrip("/")
    leaf = Path(path_pattern).name.split("*")[0]
    needles = {base, leaf} - {""}
    needles |= {str(Path(base).parent)} if "*" in Path(path_pattern).name else set()
    candidates = [*ROOT.glob("scripts/*"), *ROOT.glob("frontend/playwright.config.*"), *ROOT.glob("*.ini"), *ROOT.glob("scripts/**/*")]
    text = ""
    for c in candidates:
        if c.is_file() and c.stat().st_size < 400_000:
            try:
                text += c.read_text(errors="ignore")
            except OSError:
                pass
    # a workflow's own `run:` scripts may create the file (e.g. `--output dependency-report.md`);
    # its `path:` lines must not count, or every artifact path would vouch for itself
    for w in WORKFLOWS:
        for job in (yaml.safe_load(w.read_text()).get("jobs") or {}).values():
            text += "\n".join(str(s["run"]) for s in steps_of(job) if "run" in s)
    short = {n.removeprefix(".e2e/").removeprefix("frontend/") for n in needles}
    return any(n and n in text for n in needles | short)


def main() -> int:
    modes = git_modes()
    for wf in WORKFLOWS:
        name = wf.name
        doc = yaml.safe_load(wf.read_text())
        triggers = doc.get(True, doc.get("on"))
        if not triggers:
            err(name, "no trigger")
        jobs = doc.get("jobs") or {}
        if not jobs:
            err(name, "no jobs")
        graph = {}
        for jid, job in jobs.items():
            where = f"{name}:{jid}"
            needs = job.get("needs", [])
            needs = [needs] if isinstance(needs, str) else needs
            graph[jid] = needs
            for n in needs:
                if n not in jobs:
                    err(where, f"needs unknown job {n}")
            if "uses" in job:
                ref = job["uses"]
                if ref.startswith("./"):
                    local = ROOT / ref[2:]
                    if not local.exists():
                        err(where, f"reusable workflow {ref} does not exist")
                    else:
                        called = yaml.safe_load(local.read_text())
                        if "workflow_call" not in (called.get(True) or called.get("on") or {}):
                            err(where, f"{ref} does not declare workflow_call")
            elif "runs-on" not in job:
                err(where, "no runs-on")
            matrix = (job.get("strategy", {}) or {}).get("matrix", {}) or {}
            for i, step in enumerate(steps_of(job)):
                sw = f"{where}#{i + 1} ({step.get('name') or step.get('uses') or 'run'})"
                if ("uses" in step) == ("run" in step):
                    err(sw, "a step needs exactly one of uses/run")
                if "uses" in step:
                    u = step["uses"]
                    m = re.fullmatch(r"([\w.-]+/[\w./-]+)@([\w.-]+)", u)
                    if not m:
                        err(sw, f"uses {u!r} is not owner/repo@ref")
                    elif m.group(2) in FLOATING:
                        err(sw, f"uses {u} floats on a branch")
                    w = step.get("with") or {}
                    if u.startswith("actions/setup-node") and w.get("cache"):
                        lock = w.get("cache-dependency-path", "package-lock.json")
                        if not (ROOT / lock).exists():
                            err(sw, f"cache-dependency-path {lock} does not exist")
                    if "working-directory" in step and not (ROOT / step["working-directory"]).is_dir():
                        err(sw, f"working-directory {step['working-directory']} does not exist")
                    if u.startswith("actions/upload-artifact"):
                        paths = [p for p in str(w.get("path", "")).split() if p]
                        if not paths:
                            err(sw, "upload-artifact without path")
                        for p in paths:
                            if not produced(p):
                                err(sw, f"artifact path {p} is not produced by anything in the repository")
                if "run" in step:
                    wd = step.get("working-directory")
                    if wd and not (ROOT / wd).is_dir():
                        err(sw, f"working-directory {wd} does not exist")
                    check_run(sw, job, step, modes)
                cond = str(step.get("if", ""))
                for key, val in re.findall(r"matrix\.(\w+) == '([^']+)'", cond):
                    if val not in [str(x) for x in matrix.get(key, [])]:
                        err(sw, f"if compares matrix.{key} to {val!r}, which is not in the matrix {matrix.get(key)}")
                for key, val in re.findall(r"startsWith\(matrix\.(\w+), '([^']+)'\)", cond):
                    if not any(str(x).startswith(val) for x in matrix.get(key, [])):
                        err(sw, f"startsWith(matrix.{key}, {val!r}) matches no matrix value")
        # cycles
        seen, stack = set(), set()

        def visit(n):
            if n in stack:
                err(name, f"job dependency cycle through {n}")
                return
            if n in seen:
                return
            stack.add(n)
            for d in graph.get(n, []):
                visit(d)
            stack.discard(n)
            seen.add(n)

        for n in graph:
            visit(n)
        notes.append(f"{name}: {len(jobs)} jobs, {sum(len(steps_of(j)) for j in jobs.values())} steps")
    for n in notes:
        print("ok  ", n)
    for e in errors:
        print("FAIL", e)
    print(f"{'PASS' if not errors else 'FAIL'}: {len(WORKFLOWS)} workflows, {len(errors)} problem(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())

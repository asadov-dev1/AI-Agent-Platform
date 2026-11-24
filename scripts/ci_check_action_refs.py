#!/usr/bin/env python3
"""Check every third-party action reference in the workflows against GitHub (needs network).

    python scripts/ci_check_action_refs.py

For each ``uses: owner/repo[/subpath]@ref``: the tag/branch exists, the action's
action.yml is readable at that ref, every key under ``with:`` is a declared
input, and every input declared required (no default) is supplied. Read-only:
git ls-remote and HTTPS GETs of public raw files. Not part of the offline test
suite because it depends on github.com; run it before changing a workflow.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
seen: dict[str, set] = {}
bad = 0


def fetch_action_yml(repo: str, sub: str, ref: str) -> dict | None:
    # curl, not urllib: urllib's connect stalls on hosts without working IPv6.
    for name in ("action.yml", "action.yaml"):
        path = f"{sub}/{name}" if sub else name
        url = f"https://raw.githubusercontent.com/{repo}/{ref}/{path}"
        r = subprocess.run(["curl", "-fsS", "-m", "30", url], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if r.returncode == 0:
            return yaml.safe_load(r.stdout)
    return None


for wf in sorted((ROOT / ".github/workflows").glob("*.yml")):
    doc = yaml.safe_load(wf.read_text())
    for jid, job in (doc.get("jobs") or {}).items():
        for step in job.get("steps", []) or []:
            u = step.get("uses")
            if not u or u.startswith("./"):
                continue
            m = re.fullmatch(r"([\w.-]+/[\w.-]+)((?:/[\w./-]+)?)@([\w.-]+)", u)
            repo, sub, ref = m.group(1), m.group(2).lstrip("/"), m.group(3)
            where = f"{wf.name}:{jid} {u}"
            key = u + "|" + ",".join(sorted((step.get("with") or {}).keys()))
            if key in seen:  # identical reference and inputs already verified
                continue
            seen[key] = set()
            ls = subprocess.run(["git", "ls-remote", f"https://github.com/{repo}", f"refs/tags/{ref}", f"refs/heads/{ref}"],
                                capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
            is_sha = re.fullmatch(r"[0-9a-f]{40}", ref) is not None  # a commit pin has no tag to list
            if not is_sha and not ls.stdout.strip():
                print(f"FAIL {where}: ref {ref} does not exist in {repo}")
                bad += 1
                continue
            meta = fetch_action_yml(repo, sub, ref)
            if meta is None:
                print(f"FAIL {where}: no action.yml at that ref")
                bad += 1
                continue
            inputs = meta.get("inputs") or {}
            given = set((step.get("with") or {}).keys())
            unknown = sorted(given - set(inputs))
            missing = sorted(k for k, v in inputs.items() if (v or {}).get("required") and "default" not in (v or {}) and k not in given)
            if unknown or missing:
                print(f"FAIL {where}: unknown inputs {unknown}, required inputs not supplied {missing}")
                bad += 1
            else:
                print(flush=True, *[f"ok   {where}: exists; with={sorted(given)} all declared"])
print("PASS" if not bad else f"FAIL: {bad} problem(s)")
sys.exit(1 if bad else 0)

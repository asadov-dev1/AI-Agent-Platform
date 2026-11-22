#!/usr/bin/env python3
"""Dependency vulnerability report (Python + frontend), one document.

    scripts/dependency_report.py [--output report.md] [--json report.json] [--fail-on high]

Runs ``pip-audit`` on the exact hash-pinned locks (requirements.lock = production
scope, requirements-dev.lock = development scope; transitive pins included) and
``npm audit`` in frontend/, merges
the findings and writes a Markdown report (and optional JSON). Exit code 1 when
any finding at or above --fail-on (default: high) exists, 2 when a scanner
could not run -- a scanner that did not run is NEVER reported as "clean".
Requires network access to the advisory databases (CI has it).

The editable inputs (requirements*.txt) are never a scan source: a missing or
malformed lock, or a locked package pip-audit did not report on, is a scanner
error, not a silent fallback.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Scan sources, in scope order. Only lock files -- never requirements*.txt.
LOCKS = {"production": "requirements.lock", "development": "requirements-dev.lock"}
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)")
ORDER = ["low", "moderate", "medium", "high", "critical"]


def rank(sev: str) -> int:
    sev = (sev or "unknown").lower()
    return ORDER.index(sev) if sev in ORDER else 3  # unknown severity is treated as high


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_lock(text: str) -> dict[str, str]:
    """Return {normalized name: exact version} for every pin in a pip-compile lock.

    Continuation lines (hashes), ``# via`` comments and blank lines are skipped.
    Any other top-level line that is not an exact ``name==version`` pin raises,
    so an unpinned or unparseable entry can never drop out of the scan."""
    pins: dict[str, str] = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith((" ", "\t", "#")) or line.strip().startswith("--hash="):
            continue
        m = _PIN.match(line)
        if not m:
            raise ValueError(f"line {n}: not an exact pin: {line.strip()[:80]}")
        name = normalize(m.group(1))
        if name in pins and pins[name] != m.group(2):
            raise ValueError(f"line {n}: {name} pinned twice ({pins[name]}, {m.group(2)})")
        pins[name] = m.group(2)
    if not pins:
        raise ValueError("lock contains no pins")
    return pins


def pip_audit_cmd(lock: str) -> list[str]:
    # --disable-pip/--no-deps: audit exactly the pins in the lock, no re-resolution.
    return [sys.executable, "-m", "pip_audit", "-r", lock, "--disable-pip", "--no-deps", "-f", "json", "--progress-spinner", "off"]


def check_coverage(raw: str, pins: dict[str, str], lock: str) -> list[str]:
    """Errors for locked packages pip-audit skipped, omitted or saw at another version."""
    data = json.loads(raw)
    deps = data["dependencies"] if isinstance(data, dict) else data
    seen = {normalize(d["name"]): d for d in deps}
    errors = []
    for name, version in sorted(pins.items()):
        d = seen.get(name)
        if d is None:
            errors.append(f"{lock}: {name}=={version} not scanned by pip-audit")
        elif d.get("skip_reason"):
            errors.append(f"{lock}: {name}=={version} skipped by pip-audit: {d['skip_reason'][:120]}")
        elif d.get("version") != version:
            errors.append(f"{lock}: {name} scanned as {d.get('version')}, locked {version}")
    return errors


def parse_pip_audit(raw: str, scope: str | None = None) -> list[dict]:
    data = json.loads(raw)
    deps = data["dependencies"] if isinstance(data, dict) else data
    out = []
    for dep in deps:
        for vuln in dep.get("vulns", []):
            out.append({"ecosystem": "python", "package": dep["name"], "version": dep["version"], "id": vuln["id"],
                        **({"scope": scope} if scope else {}),
                        "aliases": vuln.get("aliases", []), "severity": "unknown",  # pip-audit carries no severity
                        "fixed_in": vuln.get("fix_versions", []), "summary": (vuln.get("description") or "")[:200]})
    return out


def parse_npm_audit(raw: str) -> list[dict]:
    data = json.loads(raw)
    out = []
    for name, info in (data.get("vulnerabilities") or {}).items():
        via = [v for v in info.get("via", []) if isinstance(v, dict)]
        out.append({"ecosystem": "npm", "package": name, "version": info.get("range", ""), "id": (via[0].get("url") if via else "") or name,
                    "aliases": [], "severity": info.get("severity", "unknown"),
                    "fixed_in": [info["fixAvailable"]["version"]] if isinstance(info.get("fixAvailable"), dict) else [],
                    "summary": (via[0].get("title") if via else "indirect (via dependency)")[:200], "direct": bool(info.get("isDirect"))})
    return out


def run(cmd: list[str], cwd: Path) -> tuple[int, str, str]:
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def collect_python(root: Path = ROOT) -> tuple[list[dict], list[str]]:
    """Audit each lock; a finding is attributed to production if the same pin is in
    the production lock, otherwise to development. Duplicates are reported once."""
    findings, scanner_errors, seen = [], [], set()
    try:
        prod = parse_lock((root / LOCKS["production"]).read_text())
    except (OSError, ValueError) as e:
        prod = {}
        scanner_errors.append(f"{LOCKS['production']} unreadable: {e}")
    for scope, lock in LOCKS.items():
        try:
            pins = prod if scope == "production" else parse_lock((root / lock).read_text())
        except (OSError, ValueError) as e:
            scanner_errors.append(f"{lock} unreadable: {e}")
            continue
        if not pins:
            continue
        code, out, err = run(pip_audit_cmd(lock), root)
        try:
            scanner_errors += check_coverage(out, pins, lock)
            for f in parse_pip_audit(out, scope):
                f["scope"] = "production" if prod.get(normalize(f["package"])) == f["version"] else "development"
                key = (normalize(f["package"]), f["version"], f["id"])
                if key not in seen:
                    seen.add(key)
                    findings.append(f)
        except (ValueError, KeyError, TypeError):
            scanner_errors.append(f"pip-audit did not produce a report for {lock} (exit {code}): {err.strip()[:200]}")
    return findings, scanner_errors


def collect() -> tuple[list[dict], list[str]]:
    findings, scanner_errors = collect_python()
    if (ROOT / "frontend" / "package-lock.json").exists():
        code, out, err = run(["npm", "audit", "--omit=dev", "--json"], ROOT / "frontend")
        try:
            findings += parse_npm_audit(out)
        except (ValueError, KeyError):
            scanner_errors.append(f"npm audit did not produce a report (exit {code}): {err.strip()[:200]}")
    return findings, scanner_errors


def render(findings: list[dict], scanner_errors: list[str]) -> str:
    lines = ["# Dependency vulnerability report", ""]
    for e in scanner_errors:
        lines.append(f"> **SCANNER FAILED:** {e}")
    counts: dict[str, int] = {}
    for f in findings:
        counts[f["severity"]] = counts.get(f["severity"], 0) + 1
    lines += [f"**{len(findings)} finding(s)** " + (", ".join(f"{n} {s}" for s, n in sorted(counts.items(), key=lambda kv: -rank(kv[0]))) or ""), ""]
    if findings:
        lines += ["| Severity | Ecosystem | Package | Version | Advisory | Fixed in |", "|---|---|---|---|---|---|"]
        for f in sorted(findings, key=lambda f: -rank(f["severity"])):
            lines.append(f"| {f['severity']} | {f['ecosystem']} | {f['package']} | {f['version']} | {f['id']} | {', '.join(f['fixed_in']) or '-'} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--output", default="dependency-report.md")
    ap.add_argument("--json", dest="json_out")
    ap.add_argument("--fail-on", default="high", choices=ORDER)
    args = ap.parse_args()
    findings, errors = collect()
    Path(args.output).write_text(render(findings, errors))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps({"findings": findings, "scanner_errors": errors}, indent=2))
    print(Path(args.output).read_text())
    if errors:
        return 2
    return 1 if any(rank(f["severity"]) >= rank(args.fail_on) for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())

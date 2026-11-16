#!/usr/bin/env python3
"""Dependency vulnerability report (Python + frontend), one document.

    scripts/dependency_report.py [--output report.md] [--json report.json] [--fail-on high]

Runs ``pip-audit`` on requirements.txt and ``npm audit`` in frontend/, merges
the findings and writes a Markdown report (and optional JSON). Exit code 1 when
any finding at or above --fail-on (default: high) exists, 2 when a scanner
could not run -- a scanner that did not run is NEVER reported as "clean".
Requires network access to the advisory databases (CI has it).
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORDER = ["low", "moderate", "medium", "high", "critical"]


def rank(sev: str) -> int:
    sev = (sev or "unknown").lower()
    return ORDER.index(sev) if sev in ORDER else 3  # unknown severity is treated as high


def parse_pip_audit(raw: str) -> list[dict]:
    data = json.loads(raw)
    deps = data["dependencies"] if isinstance(data, dict) else data
    out = []
    for dep in deps:
        for vuln in dep.get("vulns", []):
            out.append({"ecosystem": "python", "package": dep["name"], "version": dep["version"], "id": vuln["id"],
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


def collect() -> tuple[list[dict], list[str]]:
    findings, scanner_errors = [], []
    code, out, err = run([sys.executable, "-m", "pip_audit", "-r", "requirements.txt", "-f", "json", "--progress-spinner", "off"], ROOT)
    try:
        findings += parse_pip_audit(out)
    except (ValueError, KeyError):
        scanner_errors.append(f"pip-audit did not produce a report (exit {code}): {err.strip()[:200]}")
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

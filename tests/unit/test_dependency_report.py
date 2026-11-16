import importlib.util
import json
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("dependency_report", Path(__file__).resolve().parents[2] / "scripts" / "dependency_report.py")
dr = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dr)


def test_pip_audit_and_npm_audit_are_normalised_and_ranked():
    pip = json.dumps({"dependencies": [{"name": "left", "version": "1.0", "vulns": [{"id": "PYSEC-1", "fix_versions": ["1.1"], "description": "bad"}]},
                                       {"name": "clean", "version": "2.0", "vulns": []}]})
    npm = json.dumps({"vulnerabilities": {"pkg": {"severity": "critical", "isDirect": True, "range": "<2", "via": [{"title": "RCE", "url": "https://x/1"}],
                                                   "fixAvailable": {"version": "2.1.0"}}}})
    findings = dr.parse_pip_audit(pip) + dr.parse_npm_audit(npm)
    assert {(f["ecosystem"], f["package"]) for f in findings} == {("python", "left"), ("npm", "pkg")}
    report = dr.render(findings, [])
    assert report.index("critical") < report.index("unknown")  # most severe first
    assert dr.rank("critical") > dr.rank("high") > dr.rank("low") and dr.rank("weird") == dr.rank("high")  # unknown never ignored


def test_scanner_failure_is_never_reported_clean():
    assert "SCANNER FAILED" in dr.render([], ["pip-audit did not produce a report"])

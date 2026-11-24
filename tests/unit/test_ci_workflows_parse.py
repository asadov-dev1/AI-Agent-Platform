"""Workflow files must be valid YAML and every job must have steps.

Regression (2026-11-24): a `run:` plain scalar containing `--only-binary=:all: -r`
made ci.yml unparseable ("mapping values are not allowed here"); the repository
has no remote, so nothing had ever tried to run it.
"""
from pathlib import Path

import pytest
import yaml

WORKFLOWS = sorted((Path(__file__).resolve().parents[2] / ".github" / "workflows").glob("*.yml"))


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_workflow_parses_and_jobs_have_steps(path):
    doc = yaml.safe_load(path.read_text())
    assert doc["jobs"]
    for name, job in doc["jobs"].items():
        assert job.get("steps") or job.get("uses"), f"{path.name}:{name} has no steps"


def test_ci_runs_the_browser_extension_and_desktop_suites():
    jobs = yaml.safe_load((WORKFLOWS[0].parent / "ci.yml").read_text())["jobs"]
    assert set(jobs["browser-e2e"]["strategy"]["matrix"]["suite"]) == {
        "playwright", "extension-chrome", "extension-firefox", "desktop-deb"}
    assert "client-unit-tests" in jobs

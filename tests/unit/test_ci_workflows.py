"""The GitHub Actions workflows must agree with the repository (scripts/ci_verify_workflows.py).

Every defect class below was found in this repository's own workflows
(a `! grep` assertion that never fails, `npm ci` without a lock file, a
missing action tag) or is the hosted-runner equivalent of one.
"""
import importlib.util
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("ci_verify_workflows", ROOT / "scripts" / "ci_verify_workflows.py")


def load():
    mod = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(mod)
    return mod


def run(mod, capsys) -> tuple[int, str]:
    code = mod.main()
    return code, capsys.readouterr().out


def test_repository_workflows_pass_every_check(capsys):
    code, out = run(load(), capsys)
    assert code == 0, out
    assert "PASS: 3 workflows" in out


def test_lock_files_the_ci_relies_on_are_tracked():
    import subprocess

    tracked = set(subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n"))
    for lock in ("frontend/package-lock.json", "clients/desktop/package-lock.json", "clients/mobile/package-lock.json",
                 "sdks/typescript/package-lock.json", "requirements.lock", "requirements-dev.lock", "requirements-build.lock"):
        assert lock in tracked, f"{lock} is not committed, so `npm ci`/`pip --require-hashes` fails on a clean checkout"


def test_no_third_party_action_floats_on_a_branch():
    import re

    for wf in (ROOT / ".github" / "workflows").glob("*.yml"):
        for ref in re.findall(r"uses:\s*[\w./-]+@([\w.-]+)", wf.read_text()):
            assert ref not in {"main", "master", "latest", "HEAD"}, f"{wf.name}: {ref}"


@pytest.fixture
def broken_tree(tmp_path, monkeypatch):
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text('{"scripts": {"test": "x"}}')
    (tmp_path / "scripts" / "run.sh").write_text("#!/bin/sh\n")
    (tmp_path / ".github" / "workflows" / "bad.yml").write_text(textwrap.dedent("""
        name: Bad
        on: push
        jobs:
          a:
            runs-on: ubuntu-latest
            needs: [ghost]
            strategy:
              matrix:
                suite: [one, two]
            steps:
              - uses: some/action@main
              - uses: actions/setup-node@v4
                with: { node-version: 22, cache: npm, cache-dependency-path: web/package-lock.json }
              - run: |
                  ! grep -q boom out.txt
              - run: scripts/run.sh | tee out.txt
              - run: scripts/missing.sh
              - run: cd web && npm ci && npm run build
              - if: matrix.suite == 'three'
                run: echo hi
              - uses: actions/upload-artifact@v4
                with: { name: x, path: nowhere/at/all/*.log }
          b:
            runs-on: ubuntu-latest
            needs: c
            steps: [{ run: echo b }]
          c:
            runs-on: ubuntu-latest
            needs: b
            steps: [{ run: echo c }]
          d:
            uses: ./.github/workflows/not-there.yml
    """))
    mod = load()
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "WORKFLOWS", sorted((tmp_path / ".github" / "workflows").glob("*.yml")))
    monkeypatch.setattr(mod, "git_modes", lambda: {"scripts/run.sh": "100644"})
    return mod


def test_verifier_detects_each_defect_class(broken_tree, capsys):
    code, out = run(broken_tree, capsys)
    assert code == 1
    for needle in (
        "needs unknown job ghost",
        "floats on a branch",
        "cache-dependency-path web/package-lock.json does not exist",
        "does not fail the step under GitHub's default `bash -e`",
        "masks the first command's failure",
        "referenced path scripts/missing.sh does not exist",
        "is run directly but is not executable in the git index",
        "`npm ci` in web but there is no package-lock.json",
        "`npm run build` is not a script of web/package.json",
        "matrix.suite to 'three'",
        "artifact path nowhere/at/all/*.log is not produced",
        "job dependency cycle",
        "reusable workflow ./.github/workflows/not-there.yml does not exist",
    ):
        assert needle in out, f"not detected: {needle}\n{out}"

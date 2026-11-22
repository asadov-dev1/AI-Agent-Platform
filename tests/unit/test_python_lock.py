"""Regression guard: the Python dependency locks stay complete, hashed and current.

Runs scripts/check_python_lock.py against the real repository files, and
against synthetic trees to prove each failure mode is actually detected.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("check_python_lock", ROOT / "scripts" / "check_python_lock.py")
lock = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lock)

H = "--hash=sha256:" + "a" * 64


def _tree(tmp: Path, req: str, prod: str, dev_req: str = "-r requirements.txt\n", dev: str | None = None) -> Path:
    (tmp / "requirements.txt").write_text(req)
    (tmp / "requirements.lock").write_text(prod)
    (tmp / "requirements-dev.txt").write_text(dev_req)
    (tmp / "requirements-dev.lock").write_text(prod if dev is None else dev)
    (tmp / "requirements-build.txt").write_text("setuptools\n")
    (tmp / "requirements-build.lock").write_text(f"setuptools==80.0 {H}\n")
    return tmp


def test_repository_locks_pass():
    assert lock.main(["--root", str(ROOT)]) == 0


def test_dockerfile_installs_only_from_hashed_locks():
    df = (ROOT / "Dockerfile").read_text()
    installs = [l for l in df.splitlines() if "-r requirements" in l]
    assert installs, "no pip install in Dockerfile"
    for line in installs:
        assert re.search(r"-r requirements(-dev|-build)?\.lock\b", line), line
    code = "\n".join(l for l in df.splitlines() if not l.lstrip().startswith("#"))
    assert code.count("--require-hashes") == 3 and code.count("--no-deps") == 3
    # Prefix installs must not skip packages the builder already has (the build
    # lock's packaging was silently missing from the runtime image without this).
    assert code.count("--ignore-installed --prefix=") == 2


def test_release_script_verifies_installed_set_against_lock():
    s = (ROOT / "scripts" / "build_release_images.sh").read_text()
    assert "check_python_lock.py\" --root \"$WT\" --installed" in s
    assert "pip check" in s


def test_valid_tree_passes(tmp_path, capsys):
    root = _tree(tmp_path, "foo==1.0\nbar>=2,<3\n", f"foo==1.0 \\\n    {H}\n    # via -r\nbar==2.5 {H}\n")
    assert lock.main(["--root", str(root)]) == 0


@pytest.mark.parametrize(
    "req, prod, needle",
    [
        ("foo==1.0\n", "foo==1.0\n", "no sha256 hash"),
        ("foo==1.0\n", f"foo>=1.0 {H}\n", "not an exact == pin"),
        ("foo==1.0\nbaz==3\n", f"foo==1.0 {H}\n", "missing baz"),
        ("foo==1.1\n", f"foo==1.0 {H}\n", "stale lock"),
        ("foo==1.0\n", f"foo==1.0 {H}\nFoo==1.0 {H}\n", "more than once"),
    ],
)
def test_broken_lock_fails(tmp_path, capsys, req, prod, needle):
    assert lock.main(["--root", str(_tree(tmp_path, req, prod))]) == 1
    assert needle in capsys.readouterr().err


def test_dev_lock_must_agree_with_prod(tmp_path, capsys):
    root = _tree(tmp_path, "foo==1.0\n", f"foo==1.0 {H}\n", dev=f"foo==1.1 {H}\n")
    assert lock.main(["--root", str(root)]) == 1
    assert "differs from requirements.lock" in capsys.readouterr().err


def test_installed_set_must_equal_lock(tmp_path, capsys):
    root = _tree(tmp_path, "foo==1.0\n", f"foo==1.0 {H}\nbar==2.0 {H}\n")
    ok = tmp_path / "ok.txt"
    ok.write_text("bar==2.0\nfoo==1.0\npip==25.0.1\n")
    assert lock.main(["--root", str(root), "--installed", str(ok)]) == 0

    drift = tmp_path / "drift.txt"
    drift.write_text("bar==2.1\nfoo==1.0\nextra==9\n")
    assert lock.main(["--root", str(root), "--installed", str(drift)]) == 1
    err = capsys.readouterr().err
    assert "bar==2.1 but lock says 2.0" in err and "extra==9 is not in the lock" in err

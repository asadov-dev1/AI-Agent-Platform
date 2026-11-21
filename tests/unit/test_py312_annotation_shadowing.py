"""Guard for a defect class that Python 3.14 test runs cannot see.

The runtime images use Python 3.12 (Dockerfile), where method annotations are
evaluated while the class body runs. After ``def list(self)`` in a class, an
annotation ``list[str]`` in a later method of that class resolves to the method
and the module fails to import. In 2026-11 this broke app startup (webhook,
autonomy and code-connection services) while the 3.14 suite passed.
"""
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_no_class_body_annotation_uses_a_shadowed_builtin():
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "check_class_shadowing.py"), str(REPO / "app")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_checker_detects_the_pattern(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("class S:\n    def list(self): ...\n    def add(self, x: list[str]) -> None: ...\n")
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "check_class_shadowing.py"), str(bad)],
                       capture_output=True, text=True)
    assert r.returncode == 1 and "S.add" in r.stdout

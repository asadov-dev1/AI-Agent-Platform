"""Release build scripts cd into a temporary git worktree; a relative
out-dir must be made absolute before that, or the artifacts are written
inside the worktree and deleted with it (found 2026-11-24: both scripts
exited 0 and left nothing behind)."""
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


@pytest.mark.parametrize("name", ["frontend_release_build.sh", "desktop_release_build.sh"])
def test_out_dir_is_absolute_before_entering_the_worktree(name):
    lines = (SCRIPTS / name).read_text().splitlines()
    resolve = next(i for i, l in enumerate(lines) if l.startswith('OUT="$(realpath -m -- "$OUT")"'))
    first_cd = next(i for i, l in enumerate(lines) if l.lstrip().startswith('cd "$WT'))
    assigned = [i for i, l in enumerate(lines) if l.startswith("OUT=")]
    assert resolve < first_cd
    assert assigned[-1] == resolve

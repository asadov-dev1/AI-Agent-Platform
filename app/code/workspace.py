"""Filesystem layout and safe file operations for code workspaces.

    <root>/projects/<code_project_id>/repo         main checkout (read-only for users)
    <root>/projects/<code_project_id>/tasks/<id>   one git worktree per coding task
    <root>/.home                                   scratch HOME for git (no user config)

All operations are synchronous (callers use ``asyncio.to_thread``) and go
through ``resolve_in_root``; symlinks are never followed out of the
workspace and never listed, read or written.
"""
import hashlib
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from app.code.paths import (
    IGNORED_DIRS,
    UnsafePathError,
    is_ignored,
    is_secret_file,
    looks_binary,
    normalize_relative,
    resolve_in_root,
)
from app.core.config import Settings


class WorkspaceError(Exception):
    """A user-facing workspace failure."""


@dataclass(frozen=True)
class ScannedFile:
    path: str
    text: str
    sha256: str
    size: int


class Layout:
    def __init__(self, settings: Settings):
        self.root = Path(settings.code_workspace_root)

    @property
    def home(self) -> Path:
        return self.root / ".home"

    def project_dir(self, code_project_id: int) -> Path:
        return self.root / "projects" / str(int(code_project_id))

    def repo_dir(self, code_project_id: int) -> Path:
        return self.project_dir(code_project_id) / "repo"

    def task_dir(self, code_project_id: int, task_id: int) -> Path:
        return self.project_dir(code_project_id) / "tasks" / str(int(task_id))

    def ensure_root(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.home.mkdir(parents=True, exist_ok=True)


def remove_tree(path: Path, root: Path) -> None:
    """Deletes a directory, but only when it lies strictly inside ``root``."""
    real, real_root = Path(os.path.realpath(path)), Path(os.path.realpath(root))
    if real_root not in real.parents:
        raise WorkspaceError("Refusing to delete outside the workspace root")
    shutil.rmtree(real, ignore_errors=True)


def _is_real_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def list_dir(base: Path, rel: str = "") -> list[dict]:
    target = base if rel in ("", ".") else resolve_in_root(base, rel, must_exist=True)
    if not target.is_dir():
        raise WorkspaceError("Not a directory")
    entries = []
    for entry in sorted(target.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())):
        if entry.is_symlink() or entry.name == ".git" or (entry.is_dir() and entry.name in IGNORED_DIRS):
            continue
        entries.append({
            "name": entry.name,
            "path": (f"{rel.strip('/')}/{entry.name}" if rel not in ("", ".") else entry.name),
            "type": "dir" if entry.is_dir() else "file",
            "size": entry.stat().st_size if entry.is_file() else None,
        })
    return entries


def read_text(base: Path, rel: str, max_bytes: int) -> tuple[str, int]:
    """(text, size). Refuses secrets, binaries, symlinks and oversize files."""
    path = resolve_in_root(base, rel, must_exist=True)
    if is_secret_file(rel):
        raise WorkspaceError("This file looks like it holds credentials and is not readable here")
    if not _is_real_file(path) or Path(os.path.realpath(base / normalize_relative(rel))) != path:
        raise WorkspaceError("Not a regular file")
    size = path.stat().st_size
    if size > max_bytes:
        raise WorkspaceError(f"File is larger than the {max_bytes} byte limit")
    data = path.read_bytes()
    if looks_binary(data):
        raise WorkspaceError("Binary files cannot be shown as text")
    return data.decode("utf-8", "replace"), size


def write_text(base: Path, rel: str, content: str, max_bytes: int) -> int:
    rel = normalize_relative(rel)
    if is_secret_file(rel):
        raise WorkspaceError("Credential-style files cannot be written")
    data = content.encode("utf-8")
    if len(data) > max_bytes:
        raise WorkspaceError(f"Content exceeds the {max_bytes} byte file limit")
    if b"\x00" in data:
        raise WorkspaceError("Binary content is not allowed")
    target = resolve_in_root(base, rel)
    # Every existing parent must be a real directory inside the root (resolve_in_root
    # has already checked the final location after symlink resolution).
    if target.exists() and not _is_real_file(target):
        raise WorkspaceError("Not a regular file")
    target.parent.mkdir(parents=True, exist_ok=True)
    resolve_in_root(base, rel)  # re-check after creating parents
    tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    return len(data)


def delete_file(base: Path, rel: str) -> None:
    path = resolve_in_root(base, rel, must_exist=True)
    if not _is_real_file(path):
        raise WorkspaceError("Not a regular file")
    path.unlink()


def scan_files(base: Path, max_files: int, max_bytes: int) -> tuple[list[ScannedFile], int]:
    """Readable text files of a checkout -> (files, skipped count)."""
    out: list[ScannedFile] = []
    skipped = 0
    root = str(base)
    for current, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS and not os.path.islink(os.path.join(current, d)))
        for name in sorted(names):
            full = os.path.join(current, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if os.path.islink(full) or is_secret_file(rel) or is_ignored(rel):
                skipped += 1
                continue
            try:
                size = os.path.getsize(full)
                if size > max_bytes:
                    skipped += 1
                    continue
                data = Path(full).read_bytes()
            except OSError:
                skipped += 1
                continue
            if looks_binary(data):
                skipped += 1
                continue
            if len(out) >= max_files:
                skipped += 1
                continue
            out.append(ScannedFile(rel, data.decode("utf-8", "replace"), hashlib.sha256(data).hexdigest(), size))
    return out, skipped


def snapshot_for_sandbox(base: Path, max_files: int, max_total_bytes: int) -> dict[str, str]:
    """Source files of a worktree as the ``files`` mapping of a sandbox
    run. Fails rather than silently truncating, so a test run never
    reports results for a partial repository."""
    files, _ = scan_files(base, max_files + 1, 400_000)
    if len(files) > max_files:
        raise WorkspaceError(f"Repository has more than {max_files} files; too large to run in the sandbox")
    total = sum(f.size for f in files)
    if total > max_total_bytes:
        raise WorkspaceError(f"Repository source exceeds the {max_total_bytes} byte sandbox snapshot limit")
    return {f.path: f.text for f in files}


def grep(base: Path, pattern, max_matches: int, max_bytes: int, subdir: str = "") -> list[tuple[str, int, str]]:
    root = base if not subdir else resolve_in_root(base, subdir, must_exist=True)
    hits: list[tuple[str, int, str]] = []
    for current, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS and not os.path.islink(os.path.join(current, d)))
        for name in sorted(names):
            full = os.path.join(current, name)
            rel = os.path.relpath(full, base).replace(os.sep, "/")
            if os.path.islink(full) or is_secret_file(rel) or is_ignored(rel):
                continue
            try:
                if os.path.getsize(full) > max_bytes:
                    continue
                data = Path(full).read_bytes()
            except OSError:
                continue
            if looks_binary(data):
                continue
            for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                if pattern.search(line):
                    hits.append((rel, number, line.strip()[:200]))
                    if len(hits) >= max_matches:
                        return hits
    return hits

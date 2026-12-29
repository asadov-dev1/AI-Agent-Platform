"""``aiagent update``: check, upgrade and roll back the CLI safely.

* Source: ``--source`` (a local checkout of ``sdks/python``, a git URL such
  as ``git+https://host/repo.git#subdirectory=sdks/python``, or a package
  index name), remembered in the CLI config for next time.
* Check: compares the installed version with the source's version (read
  from ``pyproject.toml`` for a local path, from ``pip index versions`` for
  an index; a git source is reported as "unknown until installed").
* Upgrade: first snapshots the installed package files (package directory
  and its ``.dist-info``) into ``<config dir>/backups/<version>/``, then runs
  pip in THIS interpreter's environment, then verifies the new version
  imports and its CLI parser builds in a fresh process. If verification
  fails, the snapshot is restored automatically.
* Rollback: restores the most recent (or a named) snapshot.
Only package files are touched; configuration, keys and sessions are not.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path

from . import __version__
from . import config as cli_config

DIST = "aiagent-platform"


def _backups() -> Path:
    return cli_config.config_path().parent / "backups"


def installed_files() -> tuple[Path, Path] | None:
    """(package dir, dist-info dir) of the running installation."""
    pkg = Path(__file__).resolve().parent
    try:
        dist = metadata.distribution(DIST)
    except metadata.PackageNotFoundError:
        return None
    info = Path(str(dist._path)) if hasattr(dist, "_path") else None  # type: ignore[attr-defined]
    if info is None or not info.exists():
        return None
    return pkg, info


def _version_tuple(v: str) -> tuple:
    parts = []
    for x in re.split(r"[.+-]", v)[:4]:
        m = re.match(r"\d+", x)
        parts.append(int(m.group()) if m else 0)
    parts.extend([0] * (4 - len(parts)))
    return tuple(parts)


def source_version(source: str) -> str | None:
    p = Path(source).expanduser()
    if p.is_dir():
        m = re.search(r'^version\s*=\s*"([^"]+)"', (p / "pyproject.toml").read_text("utf-8"), re.MULTILINE) \
            if (p / "pyproject.toml").is_file() else None
        return m.group(1) if m else None
    if source.startswith(("git+", "http://", "https://")):
        return None
    proc = subprocess.run([sys.executable, "-m", "pip", "index", "versions", source], capture_output=True, text=True,
                          timeout=60, check=False)
    m = re.search(r"\(([^)]+)\)", proc.stdout)
    return m.group(1) if m else None


def status(source: str | None) -> str:
    cfg = cli_config.load()
    source = source or cfg.get("update_source")
    lines = [f"Installed: {__version__} (Python {sys.version.split()[0]}, {sys.executable})"]
    if not source:
        lines.append("No update source set. Use: aiagent update --source <path to sdks/python | git URL | package name>")
        return "\n".join(lines)
    try:
        latest = source_version(source)
    except (OSError, subprocess.SubprocessError) as exc:
        latest = None
        lines.append(f"Could not read the source version: {exc}")
    lines.append(f"Source: {source}")
    if latest is None:
        lines.append("Available: unknown for this source (run aiagent update to install its current version)")
    elif _version_tuple(latest) > _version_tuple(__version__):
        lines.append(f"Update available: {latest} (run aiagent update)")
    else:
        lines.append(f"Up to date (source has {latest})")
    snaps = sorted(p.name for p in _backups().glob("*") if p.is_dir()) if _backups().is_dir() else []
    lines.append(f"Rollback snapshots: {', '.join(snaps) or 'none'}")
    return "\n".join(lines)


def snapshot() -> Path:
    files = installed_files()
    if files is None:
        raise RuntimeError("Cannot locate the installed package files; is the CLI installed with pip/pipx?")
    pkg, info = files
    target = _backups() / f"{__version__}-{time.strftime('%Y%m%d%H%M%S')}"
    target.mkdir(parents=True, mode=0o700)
    shutil.copytree(pkg, target / pkg.name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(info, target / info.name)
    (target / "meta.json").write_text(json.dumps({"version": __version__, "pkg": str(pkg), "info": str(info),
                                                  "python": sys.executable}))
    return target


def restore(snap: Path) -> str:
    meta = json.loads((snap / "meta.json").read_text())
    pkg, info = Path(meta["pkg"]), Path(meta["info"])
    # remove whatever version is installed now (its dist-info may have another name)
    for d in pkg.parent.glob("aiagent_platform-*.dist-info"):
        shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(pkg, ignore_errors=True)
    shutil.copytree(snap / pkg.name, pkg)
    shutil.copytree(snap / info.name, info)
    return meta["version"]


def verify() -> str | None:
    """Imports the installed CLI in a fresh process. Returns the version, or None."""
    code = "import aiagent_platform, aiagent_platform.cli as c, aiagent_platform.code_app; c.build_parser(); print(aiagent_platform.__version__)"
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else None


def upgrade(source: str | None) -> int:
    cfg = cli_config.load()
    source = source or cfg.get("update_source")
    if not source:
        print("No update source. Use: aiagent update --source <path | git URL | package name>")
        return 2
    print(f"Current version {__version__}; snapshotting for rollback…")
    snap = snapshot()
    print(f"Snapshot: {snap}")
    spec = str(Path(source).expanduser().resolve()) if Path(source).expanduser().is_dir() else source
    proc = subprocess.run([sys.executable, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check", spec], check=False)
    if proc.returncode != 0:
        print("pip failed; restoring the previous version…")
        print(f"Restored {restore(snap)}.")
        return 1
    new = verify()
    if new is None:
        print("The new version failed to start; restoring the previous version…")
        print(f"Restored {restore(snap)}.")
        return 1
    cfg["update_source"] = source
    cli_config.save(cfg)
    print(f"Updated {__version__} → {new}. Roll back with: aiagent update --rollback")
    return 0


def rollback(name: str | None) -> int:
    snaps = sorted((p for p in _backups().glob("*") if (p / "meta.json").is_file()), key=lambda p: p.name) if _backups().is_dir() else []
    if name:
        snaps = [p for p in snaps if p.name.startswith(name)]
    if not snaps:
        print("No snapshot to roll back to.")
        return 1
    version = restore(snaps[-1])
    ok = verify()
    print(f"Rolled back to {version}" + ("" if ok else " (warning: it did not verify; reinstall with pip)"))
    return 0 if ok else 1

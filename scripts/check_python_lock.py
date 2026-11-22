#!/usr/bin/env python3
"""Fail unless the Python dependency locks are complete, hashed and current.

Checks (exit 1 on any failure, every problem printed):

1. Every requirement in requirements.lock / requirements-dev.lock /
   requirements-build.lock is an exact
   ``name==version`` pin with at least one ``--hash=sha256:`` entry, and no
   package appears twice. (pip's ``--require-hashes`` enforces the same at
   install time; this catches it before a build.)
2. Every requirement in requirements.txt is in requirements.lock, and its pinned
   version satisfies the input specifier. Same for requirements-dev.txt against
   requirements-dev.lock, and requirements-build.txt against its lock. A stale lock (input edited, lock not regenerated) fails.
3. Packages in both locks are pinned to the same version (dev is a superset of
   prod, constrained by it).
4. With ``--installed FILE`` (a ``pip freeze`` of a built image): the installed
   set equals the lock exactly. Only the base image's own packaging tools
   (pip, setuptools, wheel) may be present without being locked. This is the
   "resolution changed unexpectedly" check run by build_release_images.sh.

Usage:
    python3 scripts/check_python_lock.py [--root DIR] [--installed FREEZE_FILE]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

BASE_TOOLS = {"pip", "setuptools", "wheel"}
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")


def _logical_lines(text: str) -> list[str]:
    """Join backslash continuations and drop comments/blank lines."""
    out, buf = [], ""
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        buf += line
        if buf.strip():
            out.append(buf.strip())
        buf = ""
    if buf.strip():
        out.append(buf.strip())
    return out


def parse_lock(path: Path, errors: list[str]) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in _logical_lines(path.read_text()):
        if line.startswith("-"):
            errors.append(f"{path.name}: unexpected option line {line!r}")
            continue
        m = _PIN.match(line)
        if not m:
            errors.append(f"{path.name}: not an exact == pin: {line!r}")
            continue
        name = canonicalize_name(m.group(1))
        if "--hash=sha256:" not in line:
            errors.append(f"{path.name}: {name}=={m.group(2)} has no sha256 hash")
        if name in pins:
            errors.append(f"{path.name}: {name} pinned more than once")
        pins[name] = m.group(2)
    if not pins:
        errors.append(f"{path.name}: no pins found")
    return pins


def parse_inputs(path: Path, errors: list[str]) -> list[Requirement]:
    reqs: list[Requirement] = []
    for line in _logical_lines(path.read_text()):
        if line.startswith(("-r ", "-c ")):
            continue  # included file is checked on its own
        try:
            reqs.append(Requirement(line))
        except InvalidRequirement as exc:
            errors.append(f"{path.name}: cannot parse {line!r}: {exc}")
    return reqs


def check_inputs(inputs: list[Requirement], lock: dict[str, str], lock_name: str, errors: list[str]) -> None:
    for req in inputs:
        if req.marker is not None and not req.marker.evaluate({"python_version": "3.12", "sys_platform": "linux"}):
            continue
        name = canonicalize_name(req.name)
        if name not in lock:
            errors.append(f"{lock_name}: missing {req.name} (regenerate with scripts/lock_python_deps.sh)")
        elif req.specifier and not req.specifier.contains(lock[name], prereleases=True):
            errors.append(f"{lock_name}: {name}=={lock[name]} does not satisfy '{req}' (stale lock)")


def check_installed(freeze: Path, lock: dict[str, str], errors: list[str]) -> None:
    installed: dict[str, str] = {}
    for line in freeze.read_text().splitlines():
        m = _PIN.match(line.strip())
        if m:
            installed[canonicalize_name(m.group(1))] = m.group(2)
        elif line.strip():
            errors.append(f"installed: unpinned entry {line.strip()!r}")
    for name, ver in sorted(lock.items()):
        if name not in installed:
            errors.append(f"installed: {name}=={ver} is locked but not installed")
        elif installed[name] != ver:
            errors.append(f"installed: {name}=={installed[name]} but lock says {ver}")
    for name, ver in sorted(installed.items()):
        if name not in lock and name not in BASE_TOOLS:
            errors.append(f"installed: {name}=={ver} is not in the lock")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--installed", type=Path, help="pip freeze output of a built image")
    args = ap.parse_args(argv)
    root: Path = args.root
    errors: list[str] = []

    prod = parse_lock(root / "requirements.lock", errors)
    dev = parse_lock(root / "requirements-dev.lock", errors)
    check_inputs(parse_inputs(root / "requirements.txt", errors), prod, "requirements.lock", errors)
    check_inputs(parse_inputs(root / "requirements.txt", errors), dev, "requirements-dev.lock", errors)
    check_inputs(parse_inputs(root / "requirements-dev.txt", errors), dev, "requirements-dev.lock", errors)
    for name, ver in sorted(prod.items()):
        if name not in dev:
            errors.append(f"requirements-dev.lock: missing prod package {name}=={ver}")
        elif dev[name] != ver:
            errors.append(f"requirements-dev.lock: {name}=={dev[name]} differs from requirements.lock {ver}")
    build = parse_lock(root / "requirements-build.lock", errors)
    check_inputs(parse_inputs(root / "requirements-build.txt", errors), build, "requirements-build.lock", errors)
    if args.installed:
        check_installed(args.installed, prod, errors)

    for e in errors:
        print(f"LOCK CHECK FAIL: {e}", file=sys.stderr)
    if errors:
        return 1
    extra = f", installed set matches ({args.installed})" if args.installed else ""
    print(f"lock check OK: {len(prod)} prod pins, {len(dev)} dev pins, all hashed{extra}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

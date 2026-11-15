"""Tests for AppArmor profile syntax and policy integrity."""
import re
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PROFILE = REPO_ROOT / "app" / "sandbox" / "apparmor-profile"
TUNABLES_DIR = Path("/etc/apparmor.d/tunables")
BASE_ABSTRACTION = Path("/etc/apparmor.d/abstractions/base")

# @{profile_name} is supplied by the AppArmor parser, not by tunables.
PARSER_PROVIDED_VARS = {"profile_name"}

_VAR_REF = re.compile(r"@\{([A-Za-z_][A-Za-z0-9_]*)\}")
_VAR_DEF = re.compile(r"@\{([A-Za-z_][A-Za-z0-9_]*)\}\s*=")


def test_apparmor_profile_syntax():
    """AppArmor profile syntax is valid (-K avoids writing the root-owned cache)."""
    result = subprocess.run(
        ["apparmor_parser", "-Q", "-K", str(PROFILE)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"Profile syntax error: {result.stderr}"


def test_apparmor_profile_uses_standard_tunables_include():
    """Profile sources standard variables via <tunables/global>."""
    content = PROFILE.read_text(encoding="utf-8")
    assert "#include <tunables/global>" in content


def test_tunables_provide_variables_required_by_profile():
    """Every variable the profile needs is defined by the tunables include chain."""
    if not TUNABLES_DIR.is_dir() or not BASE_ABSTRACTION.is_file():
        pytest.skip("AppArmor tunables/abstractions are not installed")

    profile = PROFILE.read_text(encoding="utf-8")
    assert "#include <tunables/global>" in profile

    required = set(_VAR_REF.findall(BASE_ABSTRACTION.read_text(errors="ignore")))
    required |= set(_VAR_REF.findall(profile))
    required -= PARSER_PROVIDED_VARS

    defined = set()
    for path in TUNABLES_DIR.rglob("*"):
        if not path.is_file():
            continue
        try:
            defined |= set(_VAR_DEF.findall(path.read_text(errors="ignore")))
        except OSError:
            continue
    defined |= set(_VAR_DEF.findall(profile))

    missing = sorted(required - defined)
    assert not missing, f"Variables required but not provided by tunables: {missing}"


def test_apparmor_profile_has_correct_name():
    """Profile declares correct name."""
    with open("app/sandbox/apparmor-profile") as f:
        content = f.read()
    assert "profile docker-sandbox" in content


def test_apparmor_profile_denies_all_capabilities():
    """A bare `capability,` rule ALLOWS every capability; only an explicit
    `deny capability,` makes the profile deny-by-default."""
    content = PROFILE.read_text(encoding="utf-8")
    assert "deny capability," in content
    assert not re.search(r"(?m)^\s*capability\s*,", content), (
        "bare `capability,` would allow all capabilities"
    )


def test_apparmor_profile_denies_network():
    """A bare `network,` rule ALLOWS every network family; the profile must
    explicitly deny network access in addition to --network=none."""
    content = PROFILE.read_text(encoding="utf-8")
    assert "deny network," in content
    assert not re.search(r"(?m)^\s*network\s*,", content), (
        "bare `network,` would allow all network access"
    )


def test_apparmor_profile_denies_ptrace_and_process_memory():
    """Debugging/injection primitives are denied explicitly."""
    content = PROFILE.read_text(encoding="utf-8")
    assert "deny ptrace," in content
    assert "deny /proc/*/mem rw," in content
    assert "deny /proc/*/map_files/** rw," in content


def _signal_rules() -> list[str]:
    rules = []
    for line in PROFILE.read_text(encoding="utf-8").splitlines():
        rule = line.split("#", 1)[0].strip()
        if re.search(r"\bsignal\b", rule):
            rules.append(rule)
    return rules


def test_apparmor_profile_lets_runc_signal_the_container():
    """Without this rule the runtime's SIGKILL is denied on hosts with a
    `runc` profile and `docker rm --force` stalls for ~10 seconds."""
    assert "signal (receive) peer=runc," in _signal_rules()


def test_apparmor_profile_has_no_broad_signal_permission():
    """The runc receive rule is the only signal rule: no bare `signal,`, no
    send permission and no other peer."""
    assert _signal_rules() == ["signal (receive) peer=runc,"]


def test_apparmor_profile_denies_mount():
    """Profile denies mount operations."""
    with open("app/sandbox/apparmor-profile") as f:
        content = f.read()
    assert "deny mount," in content


def test_apparmor_profile_allows_python_node():
    """Profile allows Python and Node execution."""
    with open("app/sandbox/apparmor-profile") as f:
        content = f.read()
    assert "/usr/bin/python3 ix," in content
    assert "/usr/bin/node ix," in content


def test_apparmor_profile_allows_workspace():
    """Profile allows workspace read access."""
    with open("app/sandbox/apparmor-profile") as f:
        content = f.read()
    assert "/workspace/** r," in content


def test_apparmor_profile_allows_tmp():
    """Profile allows tmp write access."""
    with open("app/sandbox/apparmor-profile") as f:
        content = f.read()
    assert "/tmp/** rw," in content


def test_apparmor_profile_denies_dangerous_paths():
    """Profile denies dangerous filesystem paths."""
    with open("app/sandbox/apparmor-profile") as f:
        content = f.read()
    dangerous = [
        "deny /sys/** r,",
        "deny /proc/sys/** r,",
        "deny /proc/kcore r,",
        "deny /dev/** rw,",
        "deny /dev/mem rw,",
        "deny /dev/kmem rw,",
    ]
    for d in dangerous:
        assert d in content, f"Missing dangerous path restriction: {d}"

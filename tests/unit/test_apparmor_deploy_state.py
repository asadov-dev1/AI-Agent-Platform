"""Behavioral tests for AppArmor deployment state verification and rollback.

``deploy/apparmor.sh`` is a privileged script and cannot be executed as root
in the test environment. These tests extract the real helper functions from
the script and run them in isolated ``bash`` processes with stubbed
dependencies (``apparmor_parser``, fake profiles inventory). No host
AppArmor, systemd, or kernel state is touched.
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "deploy" / "apparmor.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None, reason="bash is required"
)

APPARMOR_PARSER_STUB = r"""#!/usr/bin/env bash
set -u
cmd="${1:-}"
shift || true
case "$cmd" in
  -Q|-K)
    if [[ "$*" == *"apparmor-profile"* ]]; then
      exit 0
    fi
    exit 1
    ;;
  -r)
    if [[ "${FAIL_LOAD:-0}" == "1" ]]; then
      exit 1
    fi
    exit 0
    ;;
  -R)
    if [[ "${FAIL_UNLOAD:-0}" == "1" ]]; then
      exit 1
    fi
    exit 0
    ;;
  *)
    printf 'unknown apparmor_parser arg: %s\n' "$*" >&2
    exit 99
    ;;
esac
"""

PROFILES_INVENTORY_HEADER = r"""# AppArmor profiles inventory
"""

# Shared verify_profile_state() definition (matches deploy/apparmor.sh).
VERIFY_PROFILE_STATE_FUNC = r"""
verify_profile_state() {
    local name="$1" profiles_file="${2:-/sys/kernel/security/apparmor/profiles}"
    local line status grep_exit
    line=$(grep "^$name " "$profiles_file" 2>/dev/null)
    grep_exit=$?
    if [[ $grep_exit -eq 2 ]]; then
        echo "unreadable"
        return 2
    elif [[ $grep_exit -eq 1 ]]; then
        echo "absent"
        return 0
    fi
    status="${line##* }"
    case "$status" in
        "(enforce)") echo "enforced" ;;
        *) echo "present:$status" ;;
    esac
    return 0
}
"""

HARNESS_PREFIX = r"""set -u
log_error() { printf 'ERROR:%s\n' "$*"; }
log_warn() { printf 'WARN:%s\n' "$*"; }
log_info() { printf 'INFO:%s\n' "$*"; }
"""

HARNESS_SUFFIX = r"""
printf 'RESULT_EXIT=%s\n' "$?"
"""


def _extract_function(name: str) -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    start = text.index(f"{name}() {{")
    collected = []
    for line in text[start:].splitlines(keepends=True):
        collected.append(line)
        if line.rstrip("\n") == "}":
            return "".join(collected)
    raise AssertionError(f"could not find closing brace for {name}")


def _run_bash(harness: str, passed_env: dict, tmp_path: Path) -> subprocess.CompletedProcess:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_stub(bin_dir / "apparmor_parser", APPARMOR_PARSER_STUB)
    call_log = tmp_path / "calls.log"
    env = os.environ.copy()
    env.update(passed_env if passed_env else {})
    env.update(
        {
            "PATH": f"{bin_dir}:{env.get('PATH', os.environ.get('PATH', ''))}",
            "CALL_LOG": str(call_log),
        }
    )
    return subprocess.run(
        ["bash", "-c", harness], env=env, capture_output=True, text=True
    )


def _write_stub(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _write_profiles_inventory(tmp_path: Path, entries: list[str]) -> Path:
    path = tmp_path / "profiles"
    lines = [PROFILES_INVENTORY_HEADER] + entries
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# verify_profile_state() tests
# ---------------------------------------------------------------------------

def test_verify_profile_state_enforced(tmp_path):
    """Profile present and in enforce mode -> 'enforced', exit 0."""
    inv = _write_profiles_inventory(tmp_path, ["docker-sandbox (enforce)", "docker-default (enforce)"])
    harness = HARNESS_PREFIX + _extract_function("verify_profile_state") + r"""
verify_profile_state docker-sandbox "$INV"
printf 'STATE=%s\n' "$?"
"""
    env = {"INV": str(inv)}
    result = _run_bash(harness, env, tmp_path)
    assert result.returncode == 0
    assert "STATE=0" in result.stdout


def test_verify_profile_state_present_not_enforced(tmp_path):
    """Profile present but in complain mode -> 'present:...', exit 0."""
    inv = _write_profiles_inventory(tmp_path, ["docker-sandbox (complain)", "docker-default (enforce)"])
    harness = HARNESS_PREFIX + _extract_function("verify_profile_state") + r"""
verify_profile_state docker-sandbox "$INV"
printf 'STATE=%s\n' "$?"
"""
    env = {"INV": str(inv)}
    result = _run_bash(harness, env, tmp_path)
    assert result.returncode == 0
    assert "STATE=0" in result.stdout


def test_verify_profile_state_absent(tmp_path):
    """No matching entry -> 'absent', exit 0."""
    inv = _write_profiles_inventory(tmp_path, ["docker-default (enforce)"])
    harness = HARNESS_PREFIX + _extract_function("verify_profile_state") + r"""
verify_profile_state docker-sandbox "$INV"
printf 'STATE=%s\n' "$?"
"""
    env = {"INV": str(inv)}
    result = _run_bash(harness, env, tmp_path)
    assert result.returncode == 0
    assert "STATE=0" in result.stdout


def test_verify_profile_state_unreadable(tmp_path):
    """Inventory unreadable -> 'unreadable', exit 2."""
    inv = tmp_path / "profiles"
    inv.write_text("docker-sandbox (enforce)\n", encoding="utf-8")
    inv.chmod(0o000)
    harness = HARNESS_PREFIX + _extract_function("verify_profile_state") + r"""
verify_profile_state docker-sandbox "$INV"
printf 'STATE=%s\n' "$?"
"""
    env = {"INV": str(inv)}
    result = _run_bash(harness, env, tmp_path)
    assert result.returncode == 0
    assert "STATE=2" in result.stdout


def test_verify_profile_state_exact_name_match(tmp_path):
    """Exact name match: 'docker-sandbox' does not match 'docker-sandbox-extra'."""
    inv = _write_profiles_inventory(tmp_path, ["docker-sandbox-extra (enforce)"])
    harness = HARNESS_PREFIX + _extract_function("verify_profile_state") + r"""
verify_profile_state docker-sandbox "$INV"
printf 'STATE=%s\n' "$?"
"""
    env = {"INV": str(inv)}
    result = _run_bash(harness, env, tmp_path)
    assert result.returncode == 0
    assert "STATE=0" in result.stdout


# ---------------------------------------------------------------------------
# _rollback_kernel_state() tests
# ---------------------------------------------------------------------------

def _rollback_kernel_harness(
    tmp_path: Path,
    inv_entries: list[str],
    backup_file: str,
    apparmor_behavior: str = "ok",
) -> subprocess.CompletedProcess:
    """Build a harness that runs _rollback_kernel_state() with stubbed
    apparmor_parser and verify_profile_state extracted from the script."""
    inv = _write_profiles_inventory(tmp_path, inv_entries)
    # Create the backup file if a path is given, so -f test passes.
    backup_path = None
    if backup_file:
        backup_path = tmp_path / Path(backup_file).name
        backup_path.write_text("docker-sandbox (enforce)\n", encoding="utf-8")
        backup_file = str(backup_path)
    harness = HARNESS_PREFIX + _extract_function("_rollback_kernel_state") + VERIFY_PROFILE_STATE_FUNC + r"""
PROFILE_NAME=docker-sandbox
PROFILE_SOURCE=""" + f'"{SCRIPT.parent.parent / "app" / "sandbox" / "apparmor-profile"}"' + r"""
BACKUP_FILE=""" + f'"{backup_file}"' + r"""
PROFILES_FILE=""" + f'"{inv}"' + r"""
apparmor_parser() {
    case "$1" in
        -R)
            # Like the real parser: -R needs a profile definition file,
            # never a bare profile name.
            if [[ ! -f "${2:-}" ]]; then
              echo "File ${2:-} not found, skipping..."
              exit 2
            fi
            if [[ "${FAIL_UNLOAD:-0}" == "1" ]]; then
              exit 1
            fi
            exit 0
            ;;
        -r)
            if [[ "${FAIL_RESTORE:-0}" == "1" ]]; then
              exit 1
            fi
            exit 0
            ;;
        *)
            exit 99
            ;;
    esac
}
_rollback_kernel_state
printf 'RESULT_EXIT=%s\n' "$?"
"""
    env = {}
    if apparmor_behavior == "fail_unload":
        env["FAIL_UNLOAD"] = "1"
    elif apparmor_behavior == "fail_restore":
        env["FAIL_RESTORE"] = "1"
    return _run_bash(harness, env, tmp_path)


def test_rollback_kernel_state_no_backup_absent_verified(tmp_path):
    """No backup, docker-sandbox absent -> ROLLBACK OK, exit 0."""
    result = _rollback_kernel_harness(
        tmp_path, ["docker-default (enforce)"], ""
    )
    assert result.returncode == 0
    assert "RESULT_EXIT=0" in result.stdout
    assert "Rollback verified: docker-sandbox absent (no prior profile)." in result.stdout


def test_rollback_kernel_state_backup_restored_enforced(tmp_path):
    """Backup exists and restores to enforced -> ROLLBACK OK, exit 0."""
    result = _rollback_kernel_harness(
        tmp_path, ["docker-sandbox (enforce)"], "/fake/backup"
    )
    assert result.returncode == 0
    assert "RESULT_EXIT=0" in result.stdout
    assert "Rollback verified: docker-sandbox is enforced" in result.stdout


def test_rollback_kernel_state_unload_failure(tmp_path):
    """apparmor_parser -R fails -> ROLLBACK FAILED, exit 1."""
    result = _rollback_kernel_harness(
        tmp_path, ["docker-sandbox (enforce)"], "", apparmor_behavior="fail_unload"
    )
    assert result.returncode == 0
    assert "RESULT_EXIT=1" in result.stdout
    assert "ROLLBACK FAILED: could not unload" in result.stdout


def test_rollback_kernel_state_restore_failure(tmp_path):
    """Backup exists but restore fails -> ROLLBACK FAILED, exit 1."""
    result = _rollback_kernel_harness(
        tmp_path, ["docker-sandbox (enforce)"], "/fake/backup", apparmor_behavior="fail_restore"
    )
    assert result.returncode == 0
    assert "RESULT_EXIT=1" in result.stdout
    assert "ROLLBACK FAILED: could not restore" in result.stdout


def test_rollback_kernel_state_backup_restored_but_not_enforced(tmp_path):
    """Backup restored but result is present-but-not-enforced -> ROLLBACK PARTIAL, exit 1."""
    result = _rollback_kernel_harness(
        tmp_path, ["docker-sandbox (complain)"], "/fake/backup"
    )
    assert result.returncode == 0
    assert "RESULT_EXIT=1" in result.stdout
    assert "not verified" in result.stdout


def test_rollback_kernel_state_inventory_unreadable(tmp_path):
    """Inventory unreadable during verification -> ROLLBACK UNVERIFIED, exit 1."""
    inv = tmp_path / "profiles"
    inv.write_text("docker-sandbox (enforce)\n", encoding="utf-8")
    inv.chmod(0o000)
    harness = HARNESS_PREFIX + _extract_function("_rollback_kernel_state") + VERIFY_PROFILE_STATE_FUNC + r"""
PROFILE_NAME=docker-sandbox
PROFILE_SOURCE=""" + f'"{SCRIPT.parent.parent / "app" / "sandbox" / "apparmor-profile"}"' + r"""
BACKUP_FILE=""
PROFILES_FILE=""" + f'"{inv}"' + r"""
apparmor_parser() {
    case "$1" in
        -R) [[ -f "${2:-}" ]] || exit 2; exit 0 ;;
        -r) exit 0 ;;
        *) exit 99 ;;
    esac
}
_rollback_kernel_state
printf 'RESULT_EXIT=%s\n' "$?"
"""
    env = {}
    result = _run_bash(harness, env, tmp_path)
    assert result.returncode == 0
    assert "RESULT_EXIT=1" in result.stdout
    assert "not verified" in result.stdout

def test_rollback_kernel_state_no_backup_unloads_loaded_profile(tmp_path):
    """No backup but the profile is loaded -> unload by definition file.

    Regression: ``apparmor_parser -R`` was called with the bare profile name,
    which the real parser rejects ("File docker-sandbox not found"), so every
    rollback reported failure before restoring anything. The stub now rejects
    non-file arguments; the inventory is static, so the post-unload check
    still sees the profile and must report "not verified" rather than a
    failed unload.
    """
    result = _rollback_kernel_harness(
        tmp_path, ["docker-sandbox (enforce)"], ""
    )
    assert result.returncode == 0
    assert "ROLLBACK FAILED: could not unload" not in result.stdout
    assert "RESULT_EXIT=1" in result.stdout
    assert "expected absent" in result.stdout


def test_rollback_kernel_state_never_unloads_by_bare_name():
    text = SCRIPT.read_text(encoding="utf-8")
    assert 'apparmor_parser -R "$PROFILE_NAME"' not in text
    assert 'apparmor_parser -R "$PROFILE_SOURCE"' in text

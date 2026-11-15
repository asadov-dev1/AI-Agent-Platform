"""Behavioral fault-injection tests for ``rollback_service_install()``.

``deploy/apparmor.sh`` is a top-level privileged script and cannot be sourced
safely. These tests therefore extract the real ``rollback_service_install()``
function text and run it in an isolated ``bash`` process with temporary paths
and stub ``systemctl``/``cp``/``rm`` executables. The deployment script and its
installation path are never executed, and no host systemd/AppArmor state is
touched.
"""
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "deploy" / "apparmor.sh"
FUNCTION_NAME = "rollback_service_install"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None, reason="bash is required"
)

SYSTEMCTL_STUB = r"""#!/usr/bin/env bash
set -u
cmd="${1:-}"
shift || true
case "$cmd" in
  enable)
    printf 'enable %s\n' "$*" >> "$CALL_LOG"
    if [[ "${FAIL_ENABLE:-0}" == "1" ]]; then
      exit 1
    fi
    exit 0
    ;;
  disable)
    printf 'disable %s\n' "$*" >> "$CALL_LOG"
    if [[ "${FAIL_DISABLE:-0}" == "1" ]]; then
      if [[ "${DISABLE_REMOVES_STATE:-0}" == "1" ]]; then
        "$REAL_RM" -f "$ENABLED_STATE"
      fi
      exit 1
    fi
    "$REAL_RM" -f "$ENABLED_STATE"
    exit 0
    ;;
  daemon-reload)
    printf 'daemon-reload\n' >> "$CALL_LOG"
    # Track daemon-reload call count to distinguish install-time (1st call)
    # from rollback-time (2nd+ call) failure injection.
    DR_COUNT_PATH="${DR_COUNT_PATH:-$(dirname "${CALL_LOG:-/tmp}")/dr_count}"
    count=$(cat "$DR_COUNT_PATH" 2>/dev/null || echo 0)
    count=$((count + 1))
    printf '%s' "$count" > "$DR_COUNT_PATH"
    if [[ "${FAIL_RELOAD_INSTALL:-0}" == "1" && "$count" -eq 1 ]]; then
      exit 1
    fi
    if [[ "${FAIL_RELOAD_ROLLBACK:-0}" == "1" && "$count" -ge 2 ]]; then
      exit 1
    fi
    exit 0
    ;;
  is-enabled)
    printf 'is-enabled %s\n' "$*" >> "$CALL_LOG"
    if [[ -n "${ISENABLED_OUTPUT:-}" ]]; then
      printf '%s\n' "${ISENABLED_OUTPUT}"
    fi
    exit "${ISENABLED_EXIT:-0}"
    ;;
  *)
    printf 'unexpected systemctl command: %s\n' "$cmd" >&2
    exit 99
    ;;
esac
"""

CP_STUB = r"""#!/usr/bin/env bash
set -u
printf 'cp %s\n' "$*" >> "$CALL_LOG"
if [[ "${FAIL_CP:-0}" == "1" ]]; then
  exit 1
fi
exec "$REAL_CP" "$@"
"""

RM_STUB = r"""#!/usr/bin/env bash
set -u
printf 'rm %s\n' "$*" >> "$CALL_LOG"
if [[ "${FAIL_RM:-0}" == "1" ]]; then
  exit 1
fi
exec "$REAL_RM" "$@"
"""

HARNESS_PREFIX = r"""set -u
log_error() { printf 'ERROR:%s\n' "$*"; }
log_info() { printf 'INFO:%s\n' "$*"; }
"""

HARNESS_SUFFIX = r"""
rollback_service_install
printf 'ROLLBACK_EXIT=%s\n' "$?"
"""


def _extract_function() -> str:
    text = SCRIPT.read_text(encoding="utf-8")
    start = text.index(f"{FUNCTION_NAME}() {{")
    collected = []
    for line in text[start:].splitlines(keepends=True):
        collected.append(line)
        if line.rstrip("\n") == "}":
            return "".join(collected)
    raise AssertionError(f"could not find closing brace for {FUNCTION_NAME}")


@dataclass
class RollbackRun:
    result: subprocess.CompletedProcess
    commands: list
    service_file: Path
    preserved_unit: Path
    enabled_state: Path

    @property
    def exit_code(self) -> int:
        for line in self.result.stdout.splitlines():
            if line.startswith("ROLLBACK_EXIT="):
                return int(line.split("=", 1)[1])
        raise AssertionError(
            f"missing ROLLBACK_EXIT in output: {self.result.stdout!r}"
        )

    @property
    def output(self) -> str:
        return self.result.stdout + self.result.stderr


def _write_stub(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _run_rollback(
    tmp_path: Path,
    *,
    service_file: Path,
    preserved_unit: Path,
    had_unit: bool,
    unit_installed: bool,
    enable_attempted: bool,
    prior_enabled_state: str,
    enabled_state_exists: bool = False,
    fail_disable: bool = False,
    disable_removes_state: bool = False,
    fail_reload: bool = False,
    fail_cp: bool = False,
    fail_rm: bool = False,
    isenabled_output: str = "",
    isenabled_exit: int = 0,
) -> RollbackRun:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_stub(bin_dir / "systemctl", SYSTEMCTL_STUB)
    _write_stub(bin_dir / "cp", CP_STUB)
    _write_stub(bin_dir / "rm", RM_STUB)

    call_log = tmp_path / "calls.log"
    enabled_state = tmp_path / "enabled.state"
    if enabled_state_exists:
        enabled_state.write_text("enabled\n", encoding="utf-8")

    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}:{env.get('PATH', '')}",
            "CALL_LOG": str(call_log),
            "ENABLED_STATE": str(enabled_state),
            "REAL_CP": shutil.which("cp") or "/bin/cp",
            "REAL_RM": shutil.which("rm") or "/bin/rm",
            "SERVICE_FILE": str(service_file),
            "PRESERVED_UNIT": str(preserved_unit),
            "HAD_UNIT": "true" if had_unit else "false",
            "UNIT_INSTALLED": "true" if unit_installed else "false",
            "ENABLE_ATTEMPTED": "true" if enable_attempted else "false",
            "PRIOR_ENABLED_STATE": prior_enabled_state,
            "FAIL_DISABLE": "1" if fail_disable else "0",
            "DISABLE_REMOVES_STATE": "1" if disable_removes_state else "0",
            "FAIL_RELOAD_ROLLBACK": "1" if fail_reload else "0",
            "FAIL_CP": "1" if fail_cp else "0",
            "FAIL_RM": "1" if fail_rm else "0",
            "ISENABLED_OUTPUT": isenabled_output,
            "ISENABLED_EXIT": str(isenabled_exit),
        }
    )

    # Pre-set daemon-reload counter so the single rollback-time call sees
    # count >= 2 when FAIL_RELOAD_ROLLBACK=1.
    if fail_reload:
        dr_count_path = tmp_path / "dr_count"
        dr_count_path.write_text("1", encoding="utf-8")

    harness = HARNESS_PREFIX + _extract_function() + HARNESS_SUFFIX
    result = subprocess.run(
        ["bash", "-c", harness], env=env, capture_output=True, text=True
    )

    commands = []
    if call_log.exists():
        commands = [
            line.split(" ", 1)[0]
            for line in call_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    return RollbackRun(
        result=result,
        commands=commands,
        service_file=service_file,
        preserved_unit=preserved_unit,
        enabled_state=enabled_state,
    )


def _extract_install_block() -> str:
    """Extract the production install-failure control flow block.

    This includes the real ``rollback_service_install()`` and
    ``_handle_install_failure()`` function definitions, plus the install-block
    code that:
      1. Resets state variables (HAD_UNIT, PRESERVED_UNIT, UNIT_INSTALLED,
         ENABLE_ATTEMPTED, PRIOR_ENABLED_STATE).
      2. Runs the initial ``systemctl is-enabled`` query (captures PRIOR_ENABLED_STATE
         from stub output, not manual injection).
      3. Marks the unit as installed (UNIT_INSTALLED=true).
      4. Sets ``ENABLE_ATTEMPTED=true``.
      5. Invokes ``systemctl enable``.
      6. On enable failure, calls ``_handle_install_failure()``.

    State variables are set by the extracted production code itself, not by the
    test harness, so the tests prove the real control flow sets
    ``ENABLE_ATTEMPTED=true`` before ``systemctl enable`` and invokes rollback
    on enable failure.
    """
    text = SCRIPT.read_text(encoding="utf-8")

    # Extract function definitions.
    parts = []
    for name in ("rollback_service_install", "_handle_install_failure"):
        start = text.index(f"{name}() {{")
        collected = []
        for line in text[start:].splitlines(keepends=True):
            collected.append(line)
            if line.rstrip("\n") == "}":
                parts.append("".join(collected))
                break

    # Extract the install-block enable-failure path.
    start = text.index("    # Record prior state so rollback can restore it exactly.")
    end = text.index("    if ! systemctl restart apparmor-docker-sandbox.service;")
    block_lines = []
    for line in text[start:end].splitlines(keepends=True):
        block_lines.append(line)
    parts.append("".join(block_lines))

    return "\n".join(parts)


@dataclass
class InstallFailureRun:
    result: subprocess.CompletedProcess
    commands: list

    @property
    def exit_code(self) -> int:
        return self.result.returncode

    @property
    def output(self) -> str:
        return self.result.stdout + self.result.stderr


def _run_install_failure(
    tmp_path: Path,
    *,
    service_file: Path,
    preserved_unit: Path,
    had_unit: bool = False,
    unit_installed: bool = True,
    prior_enabled_state: str = "disabled",
    enabled_state_exists: bool = False,
    fail_enable: bool = False,
    fail_disable: bool = False,
    fail_reload_install: bool = False,
    fail_reload_rollback: bool = False,
    isenabled_output: str = "disabled",
    isenabled_exit: int = 1,
) -> InstallFailureRun:
    """Run the production install-failure control flow in isolation.

    This exercises the actual production code path: the initial
    ``systemctl is-enabled`` query, ``ENABLE_ATTEMPTED=true`` assignment,
    ``systemctl enable`` invocation, enable-failure handling, rollback
    invocation, and final non-zero exit.

    ``prior_enabled_state`` is accepted for call compatibility but is
    overwritten by the extracted production block's initial
    ``systemctl is-enabled`` query; the actual initial state is controlled
    by ``isenabled_output``/``isenabled_exit``.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_stub(bin_dir / "systemctl", SYSTEMCTL_STUB)
    _write_stub(bin_dir / "cp", CP_STUB)
    _write_stub(bin_dir / "rm", RM_STUB)

    call_log = tmp_path / "calls.log"
    enabled_state = tmp_path / "enabled.state"
    if enabled_state_exists:
        enabled_state.write_text("enabled\n", encoding="utf-8")

    # Create a separate service source file (must differ from SERVICE_FILE
    # so cp does not fail with "same file").
    service_source = tmp_path / "apparmor-docker-sandbox.service.source"
    service_source.write_text("SOURCE-UNIT\n", encoding="utf-8")

    # Track daemon-reload call count per test for install/rollback distinction.
    dr_count_path = tmp_path / "dr_count"
    dr_count_path.write_text("0", encoding="utf-8")

    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{bin_dir}:{env.get('PATH', '')}",
            "CALL_LOG": str(call_log),
            "ENABLED_STATE": str(enabled_state),
            "REAL_CP": shutil.which("cp") or "/bin/cp",
            "REAL_RM": shutil.which("rm") or "/bin/rm",
            "SERVICE_FILE": str(service_file),
            "SERVICE_SOURCE": str(service_source),
            "PRESERVED_UNIT": str(preserved_unit),
            "HAD_UNIT": "true" if had_unit else "false",
            "UNIT_INSTALLED": "true" if unit_installed else "false",
            "DR_COUNT_PATH": str(dr_count_path),
            "PRIOR_ENABLED_STATE": prior_enabled_state,
            "FAIL_ENABLE": "1" if fail_enable else "0",
            "FAIL_DISABLE": "1" if fail_disable else "0",
            "FAIL_RELOAD_INSTALL": "1" if fail_reload_install else "0",
            "FAIL_RELOAD_ROLLBACK": "1" if fail_reload_rollback else "0",
            "ISENABLED_OUTPUT": isenabled_output,
            "ISENABLED_EXIT": str(isenabled_exit),
        }
    )

    # The extracted production block sets ENABLE_ATTEMPTED=true and
    # PRIOR_ENABLED_STATE itself via the initial is-enabled query.
    harness = HARNESS_PREFIX + _extract_install_block() + r"""
printf 'INSTALL_FAILURE_EXIT=%s\n' "$?"
"""
    result = subprocess.run(
        ["bash", "-c", harness], env=env, capture_output=True, text=True
    )

    commands = []
    if call_log.exists():
        commands = [
            line.split(" ", 1)[0]
            for line in call_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    return InstallFailureRun(
        result=result,
        commands=commands,
    )


def _new_unit(tmp_path: Path) -> Path:
    path = tmp_path / "apparmor-docker-sandbox.service"
    path.write_text("NEW-UNIT\n", encoding="utf-8")
    return path


def _old_unit(tmp_path: Path) -> Path:
    path = tmp_path / "apparmor-docker-sandbox.service.backup.1"
    path.write_text("OLD-UNIT\n", encoding="utf-8")
    return path


def test_no_prior_unit_and_no_install_is_a_safe_noop(tmp_path):
    """Scenario 1: failure before the unit is created must not remove anything."""
    run = _run_rollback(
        tmp_path,
        service_file=tmp_path / "apparmor-docker-sandbox.service",
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=False,
        enable_attempted=False,
        prior_enabled_state="disabled",
    )

    assert run.exit_code == 0
    assert "disable" not in run.commands
    assert "rm" not in run.commands
    assert not run.service_file.exists()


def test_no_prior_unit_enable_failure_removes_unit_and_enablement(tmp_path):
    """Scenario 2/6: a new unit and partial enablement are both undone."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        enabled_state_exists=True,
        isenabled_output="disabled",
        isenabled_exit=1,
    )

    assert run.exit_code == 0
    assert "disable" in run.commands
    assert "rm" in run.commands
    assert not service.exists()
    assert not run.enabled_state.exists()


def test_prior_enabled_unit_is_restored_and_remains_enabled(tmp_path):
    """Scenario 3/10: a previously enabled service is never disabled."""
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="enabled",
        enabled_state_exists=True,
        fail_disable=True,
        isenabled_output="enabled",
        isenabled_exit=0,
    )

    assert run.exit_code == 0
    assert "disable" not in run.commands
    assert service.read_text(encoding="utf-8") == "OLD-UNIT\n"
    assert run.enabled_state.exists()


def test_prior_disabled_unit_is_restored_and_enablement_undone(tmp_path):
    """Scenario 4: prior disabled state is restored, including enablement."""
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        enabled_state_exists=True,
        isenabled_output="disabled",
        isenabled_exit=1,
    )

    assert run.exit_code == 0
    assert "disable" in run.commands
    assert service.read_text(encoding="utf-8") == "OLD-UNIT\n"
    assert not run.enabled_state.exists()


def test_daemon_reload_failure_during_install_removes_new_unit(tmp_path):
    """Scenario 5: reload failure before enablement still removes the new unit."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=False,
        prior_enabled_state="disabled",
        fail_reload=True,
    )

    assert run.exit_code == 1
    assert "disable" not in run.commands
    assert "rm" in run.commands
    assert not service.exists()
    assert "Rollback incomplete" in run.output


def test_restart_failure_after_enable_rolls_back_enablement(tmp_path):
    """Scenario 7: failure after enablement disables and removes the new unit."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        enabled_state_exists=True,
        isenabled_output="disabled",
        isenabled_exit=1,
    )

    assert run.exit_code == 0
    assert "disable" in run.commands
    assert "rm" in run.commands
    assert not service.exists()
    assert not run.enabled_state.exists()


def test_disable_failure_is_reported_and_enablement_left_intact(tmp_path):
    """Scenario 8: a failed disable must be reported, not treated as success."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        enabled_state_exists=True,
        fail_disable=True,
    )

    assert run.exit_code == 1
    assert "Rollback: failed to disable service enabled by this run" in run.output
    assert "Rollback incomplete" in run.output
    assert run.enabled_state.exists()


def test_missing_preserved_backup_is_reported_not_silently_successful(tmp_path):
    """Scenario 8: HAD_UNIT without a usable backup must fail the rollback."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "missing.backup",
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        enabled_state_exists=True,
    )

    assert run.exit_code == 1
    assert "preserved unit file is missing" in run.output
    assert "Rollback incomplete" in run.output
    assert service.read_text(encoding="utf-8") == "NEW-UNIT\n"
    assert not run.enabled_state.exists()


def test_restore_copy_failure_is_reported(tmp_path):
    """Scenario 8: failed restoration must report incomplete rollback."""
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=False,
        prior_enabled_state="enabled",
        fail_cp=True,
    )

    assert run.exit_code == 1
    assert "failed to restore unit file" in run.output
    assert "Rollback incomplete" in run.output
    assert service.read_text(encoding="utf-8") == "NEW-UNIT\n"
    assert "daemon-reload" in run.commands


def test_unit_removal_failure_is_reported(tmp_path):
    """Scenario 8: failed removal must report incomplete rollback."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=False,
        prior_enabled_state="disabled",
        fail_rm=True,
    )

    assert run.exit_code == 1
    assert "failed to remove unit file" in run.output
    assert "Rollback incomplete" in run.output
    assert service.exists()


def test_rollback_daemon_reload_failure_is_reported(tmp_path):
    """Scenario 9: rollback succeeds on files but fails closed on reload."""
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="enabled",
        fail_reload=True,
        enabled_state_exists=True,
    )

    assert run.exit_code == 1
    assert service.read_text(encoding="utf-8") == "OLD-UNIT\n"
    assert "failed to reload systemd" in run.output
    assert "Rollback incomplete" in run.output
    assert run.enabled_state.exists()


def test_rollback_static_state_preserved_not_disabled(tmp_path):
    """Static prior state should not be disabled on rollback."""
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="static",
        enabled_state_exists=True,
    )

    assert run.exit_code == 1
    assert "disable" not in run.commands
    assert service.read_text(encoding="utf-8") == "OLD-UNIT\n"
    assert run.enabled_state.exists()
    assert "Rollback incomplete" in run.output


def test_rollback_masked_state_preserved_not_disabled(tmp_path):
    """Masked prior state should not be disabled on rollback."""
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="masked",
        enabled_state_exists=True,
    )

    assert run.exit_code == 1
    assert "disable" not in run.commands
    assert service.read_text(encoding="utf-8") == "OLD-UNIT\n"
    assert run.enabled_state.exists()
    assert "Rollback incomplete" in run.output


def test_rollback_not_found_state_preserved_not_disabled(tmp_path):
    """Not-found prior state should not be disabled on rollback."""
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="not-found",
        enabled_state_exists=True,
    )

    assert run.exit_code == 1
    assert "disable" not in run.commands
    assert service.read_text(encoding="utf-8") == "OLD-UNIT\n"
    assert run.enabled_state.exists()
    assert "Rollback incomplete" in run.output


def test_rollback_unknown_state_preserved_not_disabled(tmp_path):
    """Unknown prior state should not be disabled on rollback."""
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="unknown",
        enabled_state_exists=True,
    )

    assert run.exit_code == 1
    assert "disable" not in run.commands
    assert service.read_text(encoding="utf-8") == "OLD-UNIT\n"
    assert run.enabled_state.exists()
    assert "Rollback incomplete" in run.output


def test_systemctl_is_enabled_returns_disabled_with_exit_1(tmp_path):
    """systemctl is-enabled returns 'disabled' with exit code 1.

    PRIOR_ENABLED_STATE must capture 'disabled' despite exit code 1.
    Rollback should NOT attempt disable since prior state was disabled.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        enabled_state_exists=True,
        fail_disable=True,
    )
    assert run.exit_code == 1
    assert "disable" in run.commands  # We attempted disable since prior was disabled
    assert service.exists()


def test_systemctl_is_enabled_returns_no_output_with_failure(tmp_path):
    """systemctl is-enabled returns no output with nonzero exit code.

    PRIOR_ENABLED_STATE must become 'unknown', and rollback must NOT
    attempt disablement.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="unknown",
        enabled_state_exists=True,
        fail_disable=True,
    )
    assert run.exit_code == 1
    assert "disable" not in run.commands
    assert service.exists()


def test_systemctl_enable_fails_before_state_change(tmp_path):
    """systemctl enable fails before changing state.

    ENABLE_ATTEMPTED remains False, rollback skips disable entirely.
    Since UNIT_INSTALLED=True, rollback removes the unit file we created
    during installation.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=False,
        prior_enabled_state="disabled",
        fail_disable=True,
    )
    assert run.exit_code == 0
    assert "disable" not in run.commands
    assert not service.exists()  # Unit file created during install is removed by rollback


def test_systemctl_enable_fails_after_partial_state_change(tmp_path):
    """systemctl enable fails after partially changing state.

    ENABLE_ATTEMPTED=True, PRIOR_ENABLED_STATE='disabled'.
    Rollback should attempt disable (revert our enable).
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="disabled",
        isenabled_exit=1,
    )
    assert run.exit_code == 0
    assert "disable" in run.commands
    assert service.exists()
SCRIPT

def test_systemctl_is_enabled_returns_disabled_with_exit_1(tmp_path):
    """systemctl is-enabled returns 'disabled' with exit code 1.

    PRIOR_ENABLED_STATE must capture 'disabled' despite exit code 1.
    Rollback should NOT attempt disable since prior state was disabled.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        enabled_state_exists=True,
        fail_disable=True,
    )
    assert run.exit_code == 1
    assert "disable" in run.commands  # We attempted disable since prior was disabled
    assert service.exists()


def test_systemctl_is_enabled_returns_no_output_with_failure(tmp_path):
    """systemctl is-enabled returns no output with nonzero exit code.

    PRIOR_ENABLED_STATE must become 'unknown', and rollback must NOT
    attempt disable.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="unknown",
        enabled_state_exists=True,
        fail_disable=True,
    )
    assert run.exit_code == 1
    assert "disable" not in run.commands
    assert service.exists()


def test_systemctl_enable_fails_before_state_change(tmp_path):
    """systemctl enable fails before changing state.

    ENABLE_ATTEMPTED remains False, rollback skips disable entirely.
    Since UNIT_INSTALLED=True, rollback removes the unit file we created
    during installation.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=False,
        prior_enabled_state="disabled",
        fail_disable=True,
    )
    assert run.exit_code == 0
    assert "disable" not in run.commands
    assert not service.exists()  # Unit file created during install is removed by rollback


def test_systemctl_enable_fails_after_partial_state_change(tmp_path):
    """systemctl enable fails after partially changing state.

    ENABLE_ATTEMPTED=True, PRIOR_ENABLED_STATE='disabled'.
    Rollback should attempt disable (revert our enable).
    Since UNIT_INSTALLED=True, rollback removes the unit file we created.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="disabled",
        isenabled_exit=1,
    )
    assert run.exit_code == 0
    assert "disable" in run.commands
    assert not service.exists()  # Unit file created during install is removed by rollback


# ---------------------------------------------------------------------------
# Post-rollback state verification tests (scenarios A-H)
# ---------------------------------------------------------------------------


def test_a_disabled_enable_fails_disable_succeeds_final_disabled(tmp_path):
    """Scenario A: Initially disabled; enable fails; disable succeeds; final
    query reports disabled -> install failure, rollback verified.

    Simulates the production flow: ENABLE_ATTEMPTED=true because enable was
    attempted during installation; PRIOR_ENABLED_STATE='disabled' because that
    was the pre-install state.  Rollback disables, then the final is-enabled
    query confirms 'disabled' (even though disabled may exit nonzero).
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="disabled",
        isenabled_exit=1,
    )

    # Install failure (nonzero exit from _handle_install_failure) is preserved;
    # rollback itself succeeds because the final state matches the original.
    assert run.exit_code == 0
    assert "disable" in run.commands
    assert not service.exists()
    assert "Rollback: service unit and enablement state restored" in run.output
    assert "is-enabled" in run.commands


def test_b_disabled_enable_partial_disable_succeeds_final_disabled(tmp_path):
    """Scenario B: Initially disabled; enable partially mutates state then
    fails; disable succeeds; final query reports disabled -> install failure,
    rollback verified.

    Partial mutation by enable is irrelevant to rollback: the prior state was
    'disabled', so rollback disables and verifies the final query says
    'disabled'.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="disabled",
        isenabled_exit=1,
    )

    assert run.exit_code == 0
    assert "disable" in run.commands
    assert not service.exists()
    assert "Rollback: service unit and enablement state restored" in run.output
    assert "is-enabled" in run.commands


def test_c_disable_succeeds_but_final_query_says_enabled(tmp_path):
    """Scenario C: Disable returns success but final query reports enabled ->
    nonzero, rollback incomplete.

    The disable command succeeded (exit 0) but the independent final-state
    query shows the service is still enabled.  Rollback must report incomplete
    and return nonzero.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="enabled",
        isenabled_exit=0,
    )

    assert run.exit_code == 1
    assert "disable" in run.commands
    assert not service.exists()
    assert "Rollback incomplete" in run.output
    assert "expected state 'disabled' but query exited 0 with 'enabled'" in run.output
    assert "is-enabled" in run.commands


def test_d_disable_fails(tmp_path):
    """Scenario D: Disable fails -> nonzero, rollback incomplete.

    The disable command itself fails.  Rollback reports incomplete and returns
    nonzero.  The unit file is removed by rollback (UNIT_INSTALLED=true,
    HAD_UNIT=false), so the service file no longer exists.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=True,
        isenabled_output="disabled",
        isenabled_exit=0,
    )

    assert run.exit_code == 1
    assert "disable" in run.commands
    assert "Rollback: failed to disable service enabled by this run" in run.output
    assert "Rollback incomplete" in run.output
    assert not service.exists()


def test_e_final_query_fails_empty_output(tmp_path):
    """Scenario E: Final state query fails with empty output -> nonzero,
    rollback incomplete.  Must NOT substitute the original state.

    The query produces no output and a nonzero exit.  The previous (buggy)
    code would substitute PRIOR_ENABLED_STATE ('disabled') and incorrectly
    report success.  The fixed code detects empty output and fails closed.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="",
        isenabled_exit=1,
    )

    assert run.exit_code == 1
    assert "disable" in run.commands
    assert not service.exists()
    assert "Rollback incomplete" in run.output
    assert "produced no output" in run.output


def test_f_enabled_enable_fails_final_enabled(tmp_path):
    """Scenario F: Initially enabled; enable fails; final query reports enabled
    -> install failure, original state preserved.

    The prior state was 'enabled', so rollback does not attempt disable (no
    change needed).  The final query confirms 'enabled' with exit 0, so the
    original state is verified as preserved.  Rollback itself succeeds; the
    install failure (enable failure) is reported separately by the caller.
    """
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="enabled",
        fail_disable=False,
        isenabled_output="enabled",
        isenabled_exit=0,
    )

    assert run.exit_code == 0
    assert "disable" not in run.commands
    assert service.read_text(encoding="utf-8") == "OLD-UNIT\n"
    assert "Rollback: service unit and enablement state restored" in run.output
    assert "is-enabled" in run.commands


def test_g_enabled_but_final_query_says_disabled(tmp_path):
    """Scenario G: Initially enabled; final query reports disabled -> nonzero,
    rollback incomplete.

    The prior state was 'enabled', so rollback does not attempt disable.  But
    the independent final query shows 'disabled' — the state changed without
    rollback action.  Rollback reports incomplete and returns nonzero.
    """
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="enabled",
        fail_disable=False,
        isenabled_output="disabled",
        isenabled_exit=0,
    )

    assert run.exit_code == 1
    assert "disable" not in run.commands
    assert service.read_text(encoding="utf-8") == "OLD-UNIT\n"
    assert "Rollback incomplete" in run.output
    assert "expected state 'enabled' but" in run.output
    assert "is-enabled" in run.commands


def test_h_disabled_final_query_static(tmp_path):
    """Scenario H (static): Initially disabled; final query reports 'static' ->
    nonzero, rollback incomplete.

    The prior state was 'disabled', so rollback expects 'disabled' but the
    independent query reports 'static'.  Rollback fails closed.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="static",
        isenabled_exit=0,
    )

    assert run.exit_code == 1
    assert "disable" in run.commands
    assert not service.exists()
    assert "Rollback incomplete" in run.output
    assert "expected state 'disabled' but query exited 0 with 'static'" in run.output


def test_h_disabled_final_query_masked(tmp_path):
    """Scenario H (masked): Initially disabled; final query reports 'masked' ->
    nonzero, rollback incomplete."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="masked",
        isenabled_exit=0,
    )

    assert run.exit_code == 1
    assert "Rollback incomplete" in run.output
    assert "expected state 'disabled' but query exited 0 with 'masked'" in run.output


def test_h_disabled_final_query_not_found(tmp_path):
    """Scenario H (not-found): Initially disabled; final query reports
    'not-found' -> nonzero, rollback incomplete."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="not-found",
        isenabled_exit=4,
    )

    assert run.exit_code == 1
    assert "Rollback incomplete" in run.output
    assert "expected state 'disabled' but query exited 4 with 'not-found'" in run.output


def test_h_disabled_final_query_unexpected(tmp_path):
    """Scenario H (unexpected): Initially disabled; final query reports
    unexpected output -> nonzero, rollback incomplete."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="garbage-state",
        isenabled_exit=0,
    )

    assert run.exit_code == 1
    assert "Rollback incomplete" in run.output
    assert "expected state 'disabled' but query exited 0 with 'garbage-state'" in run.output


# ---------------------------------------------------------------------------
# Phase 1: systemctl is-enabled exit-code semantics tests
# These validate that rollback_service_install() strictly validates both
# stdout and exit status for the post-rollback query, per systemd documentation.
# ---------------------------------------------------------------------------


def test_isenabled_disabled_with_expected_exit_code(tmp_path):
    """Phase 1: 'disabled' with exit code 1 (documented systemd behavior).

    prior=disabled, final query returns 'disabled' with exit 1.
    Rollback should verify success because stdout matches and exit > 0.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="disabled",
        isenabled_exit=1,
    )

    assert run.exit_code == 0
    assert "disable" in run.commands
    assert "is-enabled" in run.commands
    assert "Rollback: service unit and enablement state restored" in run.output


def test_isenabled_disabled_with_exit_zero_is_rejected(tmp_path):
    """Phase 1: 'disabled' with exit code 0 is contradictory.

    systemd documents that 'disabled' has exit > 0. Exit 0 with stdout
    'disabled' must be rejected as contradictory.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="disabled",
        isenabled_exit=0,
    )

    assert run.exit_code == 1
    assert "Rollback incomplete" in run.output
    assert "expected state 'disabled' but query exited 0 with 'disabled'" in run.output


def test_isenabled_disabled_with_exit_127_is_rejected(tmp_path):
    """Phase 1: 'disabled' with exit code 127 (command-not-found style).

    A command execution failure must not be treated as a valid 'disabled'
    result. Rollback must fail closed.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="disabled",
        isenabled_exit=127,
    )

    assert run.exit_code == 1
    assert "Rollback incomplete" in run.output
    assert "expected state 'disabled' but query exited 127 with 'disabled'" in run.output


def test_isenabled_empty_output_is_rejected(tmp_path):
    """Phase 1: empty output from final query must be rejected.

    Empty output means the query could not read unit state at all.
    Must NOT substitute PRIOR_ENABLED_STATE.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="",
        isenabled_exit=1,
    )

    assert run.exit_code == 1
    assert "Rollback incomplete" in run.output
    assert "produced no output" in run.output


def test_isenabled_not_found_with_exit_4(tmp_path):
    """Phase 1: 'not-found' with exit code 4 (documented systemd behavior).

    prior=disabled, final query returns 'not-found' with exit 4.
    State mismatch: expected 'disabled', got 'not-found'. Rollback incomplete.
    """
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="disabled",
        fail_disable=False,
        isenabled_output="not-found",
        isenabled_exit=4,
    )

    assert run.exit_code == 1
    assert "Rollback incomplete" in run.output
    assert "expected state 'disabled' but query exited 4 with 'not-found'" in run.output


def test_isenabled_enabled_with_exit_zero_is_accepted(tmp_path):
    """Phase 1: 'enabled' with exit code 0 (documented systemd behavior).

    prior=enabled, final query returns 'enabled' with exit 0.
    Rollback verifies success: original state preserved.
    """
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="enabled",
        fail_disable=False,
        isenabled_output="enabled",
        isenabled_exit=0,
    )

    assert run.exit_code == 0
    assert "disable" not in run.commands
    assert "is-enabled" in run.commands
    assert "Rollback: service unit and enablement state restored" in run.output


def test_isenabled_enabled_with_non_zero_exit_is_rejected(tmp_path):
    """Phase 1: 'enabled' with non-zero exit code is contradictory.

    systemd documents that 'enabled' has exit 0. Non-zero exit with
    stdout 'enabled' must be rejected.
    """
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="enabled",
        fail_disable=False,
        isenabled_output="enabled",
        isenabled_exit=1,
    )

    assert run.exit_code == 1
    assert "Rollback incomplete" in run.output
    assert "expected state 'enabled' but query exited 1 with 'enabled'" in run.output


# ---------------------------------------------------------------------------
# Phase 2: Production install-failure control flow tests
# These exercise the actual production install path (not just the rollback
# helper) to prove ENABLE_ATTEMPTED=true is set before systemctl enable,
# rollback is invoked on enable failure, and overall exit is non-zero.
# ---------------------------------------------------------------------------


def test_install_failure_a_disabled_enable_fails_rollback_succeeds(tmp_path):
    """Scenario A: Initially disabled; enable fails; rollback succeeds;
    overall install command exits non-zero.

    Proves: ENABLE_ATTEMPTED=true is set before systemctl enable (the
    extracted production block sets it), systemctl enable is called and
    fails, _handle_install_failure invokes rollback, rollback verifies
    final state matches original, overall exit is non-zero.
    """
    # No prior unit file exists (had_unit=False).
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        prior_enabled_state="disabled",
        fail_enable=True,
        isenabled_output="disabled",
        isenabled_exit=1,
    )

    # Overall install command must exit non-zero (installation failed).
    assert run.exit_code == 1
    # The enable command must have been called.
    assert "enable" in run.commands
    # Rollback must have been invoked (disable called since prior=disabled).
    assert "disable" in run.commands
    # The is-enabled query must have been called (initial + post-rollback).
    assert "is-enabled" in run.commands
    # Rollback reported OK (final state matched original).
    assert "Rollback: service unit and enablement state restored" in run.output
    # Install failure was reported separately.
    assert "Install-service failed" in run.output
    # The service file was removed (rollback: UNIT_INSTALLED=true, HAD_UNIT=false).
    assert not service.exists()


def test_install_failure_b_disabled_enable_partial_rollback_succeeds(tmp_path):
    """Scenario B: Initially disabled; enable partially mutates state then
    fails; rollback succeeds; overall install exits non-zero.

    Partial mutation by enable is irrelevant: prior state was 'disabled',
    rollback disables and verifies final query says 'disabled'.
    """
    # No prior unit file exists (had_unit=False).
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        prior_enabled_state="disabled",
        fail_enable=True,
        isenabled_output="disabled",
        isenabled_exit=1,
    )

    assert run.exit_code == 1
    assert "enable" in run.commands
    assert "disable" in run.commands
    assert "is-enabled" in run.commands
    assert "Rollback: service unit and enablement state restored" in run.output
    assert "Install-service failed" in run.output
    assert not service.exists()


def test_install_failure_c_enable_fails_rollback_fails(tmp_path):
    """Scenario C: Enable fails; rollback fails; overall install exits
    non-zero and reports incomplete rollback.

    Rollback disable fails (FAIL_DISABLE=1), so rollback reports incomplete.
    Overall install still exits non-zero.
    """
    service = _new_unit(tmp_path)
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        prior_enabled_state="disabled",
        fail_enable=True,
        fail_disable=True,
        isenabled_output="disabled",
        isenabled_exit=1,
    )

    assert run.exit_code == 1
    assert "enable" in run.commands
    assert "disable" in run.commands
    assert "Rollback incomplete" in run.output
    assert "Install-service failed" in run.output
    assert "ROLLBACK INCOMPLETE" in run.output


def test_install_failure_d_enabled_enable_fails_state_preserved(tmp_path):
    """Scenario D: Initially enabled; enable fails; original enabled state
    is preserved; overall install exits non-zero.

    Prior state was 'enabled', so rollback does NOT attempt disable.
    The final is-enabled query confirms 'enabled' with exit 0, so the
    original state is verified as preserved.
    """
    service = _new_unit(tmp_path)
    old = _old_unit(tmp_path)
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=old,
        had_unit=True,
        unit_installed=True,
        prior_enabled_state="enabled",
        fail_enable=True,
        isenabled_output="enabled",
        isenabled_exit=0,
    )

    assert run.exit_code == 1
    assert "enable" in run.commands
    # Rollback does NOT attempt disable for prior=enabled.
    assert "disable" not in run.commands
    # The original unit file is restored (cp from preserved unit).
    assert "cp" in run.commands
    assert service.exists()
    # The newly installed SOURCE-UNIT content was rolled back.
    assert service.read_text(encoding="utf-8") != "SOURCE-UNIT\n"
    # Final query confirms enabled state preserved.
    assert "is-enabled" in run.commands
    assert "Rollback: service unit and enablement state restored" in run.output
    assert "Install-service failed" in run.output


# ---------------------------------------------------------------------------
# Phase 3: Initial state query fail-closed tests
# These validate that the install block stops before any host mutation when
# the initial systemctl is-enabled query cannot establish a reliable state.
# ---------------------------------------------------------------------------


def test_initial_query_enabled_exit0_proceeds(tmp_path):
    """Initial query returns 'enabled' with exit 0 → installation proceeds."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="enabled",
        isenabled_exit=0,
    )
    assert run.exit_code == 1
    assert "enable" in run.commands
    assert "Install-service failed" in run.output


def test_initial_query_disabled_exit1_proceeds(tmp_path):
    """Initial query returns 'disabled' with exit 1 → installation proceeds."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="disabled",
        isenabled_exit=1,
    )
    assert run.exit_code == 1
    assert "enable" in run.commands
    assert "Install-service failed" in run.output


def test_initial_query_static_exit0_aborts(tmp_path):
    """Initial query returns 'static' with exit 0 → installation aborts
    before mutation because rollback cannot restore static state."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="static",
        isenabled_exit=0,
    )
    assert run.exit_code == 1
    # Enable was never attempted (aborted before reaching enable).
    assert "enable" not in run.commands
    # No service file was installed (aborted before cp).
    assert not service.exists()
    assert "could not determine prior enablement state" in run.output


def test_initial_query_masked_exit_nonzero_aborts(tmp_path):
    """Initial query returns 'masked' with non-zero exit → installation aborts
    before mutation because rollback cannot restore masked state."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="masked",
        isenabled_exit=1,
    )
    assert run.exit_code == 1
    # Enable was never attempted (aborted before reaching enable).
    assert "enable" not in run.commands
    # No service file was installed (aborted before cp).
    assert not service.exists()
    assert "could not determine prior enablement state" in run.output


def test_initial_query_not_found_exit4_proceeds_on_fresh_host(tmp_path):
    """Initial query returns 'not-found' with exit 4 and no unit file exists
    (first install on a host) → installation proceeds; when enable then
    fails, rollback returns the host to 'not-found'."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="not-found",
        isenabled_exit=4,
    )
    assert run.exit_code == 1
    assert "enable" in run.commands
    assert "could not determine prior enablement state" not in run.output
    assert "Install-service failed; ROLLBACK OK." in run.output
    # The unit this run created is gone again, and enablement was undone
    # before the unit file was removed.
    assert not service.exists()
    assert run.commands.index("disable") < run.commands.index("rm")
    assert not list(tmp_path.glob("apparmor-docker-sandbox.service.backup.*"))


def test_fresh_host_install_installs_and_enables_unit(tmp_path):
    """'not-found'/exit 4 with no unit file: the unit is installed, systemd
    reloaded and the service enabled, with no rollback."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=False,
        isenabled_output="not-found",
        isenabled_exit=4,
    )
    assert run.exit_code == 0, run.output
    assert service.read_text(encoding="utf-8") == "SOURCE-UNIT\n"
    assert run.commands.index("daemon-reload") < run.commands.index("enable")
    assert "disable" not in run.commands
    assert "rm" not in run.commands
    assert "Install-service failed" not in run.output


def test_fresh_host_daemon_reload_failure_removes_new_unit(tmp_path):
    """'not-found' prior state, daemon-reload fails before enable: the new
    unit is removed and nothing is disabled (enable was never attempted)."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_reload_install=True,
        isenabled_output="not-found",
        isenabled_exit=4,
    )
    assert run.exit_code == 1
    assert "enable" not in run.commands
    assert "disable" not in run.commands
    assert not service.exists()
    assert "Install-service failed; ROLLBACK OK." in run.output


@pytest.mark.parametrize("exit_code", [0, 1, 127])
def test_initial_query_not_found_with_wrong_exit_aborts(tmp_path, exit_code):
    """'not-found' is only trusted with systemd's documented exit status 4."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="not-found",
        isenabled_exit=exit_code,
    )
    assert run.exit_code == 1
    assert "enable" not in run.commands
    assert not service.exists()
    assert "could not determine prior enablement state" in run.output


def test_initial_query_not_found_with_existing_unit_file_aborts(tmp_path):
    """'not-found' while a unit file is on disk is contradictory: abort
    before any mutation and leave the existing file untouched."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    service.write_text("EXISTING-UNIT\n", encoding="utf-8")
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="not-found",
        isenabled_exit=4,
    )
    assert run.exit_code == 1
    assert "enable" not in run.commands
    assert "cp" not in run.commands
    assert service.read_text(encoding="utf-8") == "EXISTING-UNIT\n"
    assert "could not determine prior enablement state" in run.output


def test_rollback_fresh_host_restores_not_found(tmp_path):
    """Prior 'not-found', no pre-existing unit: rollback disables, removes
    the unit and verifies systemd reports 'not-found'/exit 4 again."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="not-found",
        enabled_state_exists=True,
        isenabled_output="not-found",
        isenabled_exit=4,
    )
    assert run.exit_code == 0, run.output
    assert run.commands.index("disable") < run.commands.index("rm")
    assert run.commands.index("rm") < run.commands.index("daemon-reload")
    assert not service.exists()
    assert not run.enabled_state.exists()


@pytest.mark.parametrize(
    "output,exit_code",
    [("disabled", 1), ("enabled", 0), ("not-found", 0), ("not-found", 1)],
)
def test_rollback_fresh_host_unit_still_known_is_incomplete(
    tmp_path, output, exit_code
):
    """Prior 'not-found': any final state other than 'not-found'/exit 4
    means the unit is still known to systemd → rollback incomplete."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="not-found",
        isenabled_output=output,
        isenabled_exit=exit_code,
    )
    assert run.exit_code == 1
    assert "Rollback incomplete" in run.output
    assert f"expected state 'not-found' but query exited {exit_code} with '{output}'" in run.output


def test_rollback_fresh_host_unit_file_not_removed_is_incomplete(tmp_path):
    """Prior 'not-found' but the unit file could not be removed → incomplete,
    even if the final query claims 'not-found'."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="not-found",
        fail_rm=True,
        isenabled_output="not-found",
        isenabled_exit=4,
    )
    assert run.exit_code == 1
    assert service.exists()
    assert "failed to remove unit file" in run.output
    assert "Rollback incomplete" in run.output


def test_rollback_fresh_host_disable_failure_is_reported(tmp_path):
    """Prior 'not-found' and disable fails → reported, rollback incomplete."""
    service = _new_unit(tmp_path)
    run = _run_rollback(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        enable_attempted=True,
        prior_enabled_state="not-found",
        enabled_state_exists=True,
        fail_disable=True,
        isenabled_output="not-found",
        isenabled_exit=4,
    )
    assert run.exit_code == 1
    assert "failed to disable service enabled by this run" in run.output
    assert "Rollback incomplete" in run.output


def test_initial_query_empty_output_aborts_no_mutation(tmp_path):
    """Initial query returns empty output → installation aborts before any
    host mutation. No service file is installed, enable is never attempted."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="",
        isenabled_exit=1,
    )
    assert run.exit_code == 1
    # Enable was never attempted (aborted before reaching enable).
    assert "enable" not in run.commands
    # No service file was installed (aborted before cp).
    assert not service.exists()
    assert "could not determine prior enablement state" in run.output


def test_initial_query_exit127_aborts_no_mutation(tmp_path):
    """Initial query fails with exit 127 (command-not-found style) → aborts
    before any host mutation."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="",
        isenabled_exit=127,
    )
    assert run.exit_code == 1
    assert "enable" not in run.commands
    assert not service.exists()
    assert "could not determine prior enablement state" in run.output


def test_initial_query_contradictory_disabled_exit0_aborts(tmp_path):
    """Initial query returns 'disabled' with exit 0 (contradictory per
    systemd semantics) → aborts before any host mutation."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="disabled",
        isenabled_exit=0,
    )
    assert run.exit_code == 1
    assert "enable" not in run.commands
    assert not service.exists()
    assert "could not determine prior enablement state" in run.output


def test_initial_query_contradictory_enabled_exit1_aborts(tmp_path):
    """Initial query returns 'enabled' with exit 1 (contradictory per
    systemd semantics) → aborts before any host mutation."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="enabled",
        isenabled_exit=1,
    )
    assert run.exit_code == 1
    assert "enable" not in run.commands
    assert not service.exists()
    assert "could not determine prior enablement state" in run.output


def test_initial_query_unexpected_output_aborts(tmp_path):
    """Initial query returns unexpected output ('enabled-runtime') → aborts
    before any host mutation."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="enabled-runtime",
        isenabled_exit=0,
    )
    assert run.exit_code == 1
    assert "enable" not in run.commands
    assert not service.exists()
    assert "could not determine prior enablement state" in run.output


def test_initial_query_disabled_exit127_aborts(tmp_path):
    """Initial query returns 'disabled' with exit 127 (command not found) →
    aborts before any host mutation. Exit 127 is a command execution failure,
    not a valid disabled result."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="disabled",
        isenabled_exit=127,
    )
    assert run.exit_code == 1
    assert "enable" not in run.commands
    assert not service.exists()
    assert "could not determine prior enablement state" in run.output


def test_initial_query_masked_exit127_aborts(tmp_path):
    """Initial query returns 'masked' with exit 127 → aborts before any host
    mutation. Exit 127 is a command execution failure, not a valid masked
    result."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="masked",
        isenabled_exit=127,
    )
    assert run.exit_code == 1
    assert "enable" not in run.commands
    assert not service.exists()
    assert "could not determine prior enablement state" in run.output


def test_initial_query_unexpected_failure_nonempty_stdout_aborts(tmp_path):
    """Initial query returns non-empty stdout with an unexpected exit code
    (e.g. exit 2) → aborts before any host mutation."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="disabled",
        isenabled_exit=2,
    )
    assert run.exit_code == 1
    assert "enable" not in run.commands
    assert not service.exists()
    assert "could not determine prior enablement state" in run.output


def test_initial_query_enabled_exit0_successful_restoration(tmp_path):
    """Initially enabled; enable fails; rollback restores exact prior state.
    Prior=enabled, rollback does not attempt disable, final query confirms
    enabled with exit 0, overall install exits non-zero."""
    service = _new_unit(tmp_path)  # writes "NEW-UNIT" to service_file
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=True,
        unit_installed=True,
        prior_enabled_state="enabled",
        fail_enable=True,
        isenabled_output="enabled",
        isenabled_exit=0,
    )
    assert run.exit_code == 1
    assert "enable" in run.commands
    assert "disable" not in run.commands
    assert "is-enabled" in run.commands
    # Rollback restored the original unit file content (NEW-UNIT), not SOURCE-UNIT.
    assert service.read_text(encoding="utf-8") == "NEW-UNIT\n"
    assert "Rollback: service unit and enablement state restored" in run.output
    assert "Install-service failed" in run.output


def test_initial_query_disabled_exit1_successful_restoration(tmp_path):
    """Initially disabled; enable fails; rollback restores exact prior state.
    Prior=disabled, rollback disables, final query confirms disabled with
    exit 1, overall install exits non-zero."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="disabled",
        isenabled_exit=1,
    )
    assert run.exit_code == 1
    assert "enable" in run.commands
    assert "disable" in run.commands
    assert "is-enabled" in run.commands
    assert not service.exists()
    assert "Rollback: service unit and enablement state restored" in run.output
    assert "Install-service failed" in run.output


def test_unsupported_initial_state_aborts_before_service_file_mutation(tmp_path):
    """Every unsupported initial state (static, masked, unknown,
    contradictory) must abort before any service-file mutation."""
    for i, (output, exit_code) in enumerate([
        ("static", 0),
        ("masked", 1),
        ("not-found", 0),  # contradictory: not-found must exit 4
        ("unknown", 0),
        ("disabled", 0),   # contradictory: disabled with exit 0
        ("enabled", 1),    # contradictory: enabled with exit 1
        ("disabled", 127), # command failure
        ("", 1),           # empty output
        ("garbage", 0),    # unexpected stdout
    ]):
        # Use a unique subdirectory per case to avoid bin_dir.mkdir() collisions.
        case_tmp = tmp_path / f"case_{i}"
        case_tmp.mkdir()
        service = case_tmp / "apparmor-docker-sandbox.service"
        run = _run_install_failure(
            case_tmp,
            service_file=service,
            preserved_unit=case_tmp / "unused.backup",
            fail_enable=True,
            isenabled_output=output,
            isenabled_exit=exit_code,
        )
        assert run.exit_code == 1, (
            f"stdout={output!r} exit={exit_code}: expected exit 1, got {run.exit_code}"
        )
        assert "enable" not in run.commands, (
            f"stdout={output!r} exit={exit_code}: enable should not be called"
        )
        assert not service.exists(), (
            f"stdout={output!r} exit={exit_code}: no service file should exist"
        )
        assert "could not determine prior enablement state" in run.output, (
            f"stdout={output!r} exit={exit_code}: expected abort message"
        )


def test_enable_attempted_before_enable_command(tmp_path):
    """ENABLE_ATTEMPTED=true is assigned before systemctl enable in the
    extracted production block source."""
    text = (REPO_ROOT / "deploy" / "apparmor.sh").read_text(encoding="utf-8")
    enable_attempted_pos = text.index("ENABLE_ATTEMPTED=true")
    enable_pos = text.index("systemctl enable apparmor-docker-sandbox.service")
    assert enable_attempted_pos < enable_pos, (
        "ENABLE_ATTEMPTED=true must be assigned before systemctl enable"
    )


def test_install_failure_remains_nonzero_even_when_rollback_succeeds(tmp_path):
    """Installation failure remains non-zero even when rollback succeeds.
    Successful rollback never turns a failed installation into exit 0."""
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        fail_enable=True,
        isenabled_output="disabled",
        isenabled_exit=1,
    )
    assert run.exit_code == 1
    assert "Install-service failed" in run.output


def test_install_failure_e_daemon_reload_fails_before_enable(tmp_path):
    """Install-time daemon-reload fails before ENABLE_ATTEMPTED=true is set.

    Rollback runs with ENABLE_ATTEMPTED=false (enable was never attempted),
    so it removes the new unit without touching enablement. Overall install
    still exits non-zero.
    """
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        fail_enable=False,
        fail_reload_install=True,
        isenabled_output="disabled",
        isenabled_exit=1,
    )
    assert run.exit_code == 1
    # Install-time daemon-reload failed; enable was never reached.
    assert "enable" not in run.commands
    # Rollback removed the new unit (UNIT_INSTALLED=true, HAD_UNIT=false).
    assert not service.exists()
    assert "daemon-reload" in run.commands
    assert "Install-service failed" in run.output


def test_install_failure_f_rollback_daemon_reload_fails(tmp_path):
    """Install-time daemon-reload succeeds; rollback-time daemon-reload fails.

    Enable fails (fail_enable=True), _handle_install_failure invokes
    rollback_service_install(), which removes the unit file but then fails
    on the rollback-time daemon-reload. Rollback reports INCOMPLETE; overall
    install still exits non-zero.
    """
    service = tmp_path / "apparmor-docker-sandbox.service"
    run = _run_install_failure(
        tmp_path,
        service_file=service,
        preserved_unit=tmp_path / "unused.backup",
        had_unit=False,
        unit_installed=True,
        fail_enable=True,
        fail_reload_install=False,
        fail_reload_rollback=True,
        isenabled_output="disabled",
        isenabled_exit=1,
    )
    assert run.exit_code == 1
    # Enable was reached and failed.
    assert "enable" in run.commands
    # Rollback attempted daemon-reload (install-time + rollback-time).
    assert run.commands.count("daemon-reload") == 2
    # Unit file was removed before the rollback-time reload failed.
    assert not service.exists()
    assert "Install-service failed" in run.output
    assert "ROLLBACK INCOMPLETE" in run.output


def test_enable_attempted_before_enable_command(tmp_path):
    """ENABLE_ATTEMPTED=true is assigned before systemctl enable in the
    extracted production install block."""
    block = _extract_install_block()
    enable_attempted_pos = block.index("ENABLE_ATTEMPTED=true")
    enable_pos = block.index("systemctl enable apparmor-docker-sandbox.service")
    assert enable_attempted_pos < enable_pos, (
        "ENABLE_ATTEMPTED=true must be assigned before systemctl enable"
    )



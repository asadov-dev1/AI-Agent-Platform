"""Static checks for the AppArmor deployment script.

These tests never execute ``deploy/apparmor.sh`` and never modify host AppArmor
or systemd state. They validate shell syntax and the security-relevant
structure of the deployment script.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "deploy" / "apparmor.sh"
SERVICE = REPO_ROOT / "deploy" / "apparmor-load.service"
PROFILE = REPO_ROOT / "app" / "sandbox" / "apparmor-profile"


def _script_text() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def test_repository_layout_exists():
    assert SCRIPT.is_file()
    assert SERVICE.is_file()
    assert PROFILE.is_file()


def test_shell_syntax_is_valid():
    result = subprocess.run(
        ["bash", "-n", str(SCRIPT)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_profile_source_resolves_to_existing_profile():
    text = _script_text()
    assert '../app/sandbox/apparmor-profile' in text

    resolved = (SCRIPT.parent / ".." / "app" / "sandbox" / "apparmor-profile").resolve()
    assert resolved == PROFILE.resolve()
    assert resolved.is_file()


def test_validation_is_cache_disabled_and_precedes_install():
    text = _script_text()
    assert 'apparmor_parser -Q -K "$PROFILE_SOURCE"' in text

    validate_pos = text.index('apparmor_parser -Q -K "$PROFILE_SOURCE"')
    install_pos = text.index('cp "$PROFILE_SOURCE" "$tmp_install"')
    assert validate_pos < install_pos, "validation must run before the profile is installed"


def test_idempotency_uses_cmp_s():
    text = _script_text()
    assert 'cmp -s "$PROFILE_SOURCE" "$PROFILE_DEST"' in text


def test_backup_file_uses_restrictive_permissions():
    text = _script_text()
    assert 'chmod 600 "$BACKUP_FILE"' in text
    assert 'install -d -m 0700 -o root -g root "$BACKUP_DIR"' in text


def test_backup_is_never_written_into_the_profile_directory():
    """A backup inside /etc/apparmor.d is loaded as a duplicate profile.

    apparmor.service parses every file in the profile directory except a
    fixed list of packaging suffixes, so ``docker-sandbox.backup.<ts>`` there
    is a second, stale ``docker-sandbox`` definition at the next boot.
    """
    text = _script_text()
    assert 'BACKUP_DIR="/var/backups/ai-agent-platform/apparmor"' in text
    assert 'BACKUP_FILE="$BACKUP_DIR/' in text
    assert '${PROFILE_DEST}.backup' not in text
    assert 'BACKUP_FILE="/etc/apparmor.d' not in text


@pytest.mark.skipif(
    shutil.which("apparmor_parser") is None, reason="apparmor_parser not installed"
)
def test_parser_loads_backup_named_files_from_a_profile_directory(tmp_path):
    """Regression evidence for why the backup location matters."""
    (tmp_path / "docker-sandbox").write_bytes(PROFILE.read_bytes())
    (tmp_path / "docker-sandbox.backup.1730000000").write_bytes(PROFILE.read_bytes())
    result = subprocess.run(
        ["apparmor_parser", "-N", str(tmp_path)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split().count("docker-sandbox") == 2


def test_existing_backup_is_never_overwritten():
    text = _script_text()
    assert "refusing to overwrite" in text
    exists_check = text.index('if [[ -e "$BACKUP_FILE" ]]; then')
    copy = text.index('cp "$PROFILE_DEST" "$BACKUP_FILE"')
    assert exists_check < copy


def test_failed_load_restores_the_on_disk_profile():
    text = _script_text()
    assert "_rollback_profile_file() {" in text
    # Every profile-deploy failure path goes through the combined rollback.
    assert text.count("\n    _rollback_profile_deploy\n") + text.count(
        "\n        _rollback_profile_deploy\n"
    ) == 3


def test_current_file_with_unenforced_kernel_state_is_reloaded_not_rejected():
    text = _script_text()
    assert "present but not enforced" not in text
    assert "is on disk but not enforced; reloading" in text


def test_fail_closed_on_non_enforced_profile():
    text = _script_text()
    # verify_profile_state() returns "enforced" only when the inventory is
    # readable and the profile status is "(enforce)". Any other state
    # (present-but-not-enforced, absent, unreadable) fails closed.
    assert "verify_profile_state" in text
    assert "Deployment must fail closed: profile must be in enforce mode" in text
    assert "enforced" in text


def test_service_unit_validator_works_before_installation():
    text = _script_text()
    assert 'systemd-analyze verify "$SERVICE_SOURCE"' in text
    assert 'systemctl list-unit-files "$SERVICE_SOURCE"' not in text

    exists_pos = text.index('if [[ ! -f "$SERVICE_SOURCE" ]]')
    verify_pos = text.index('systemd-analyze verify "$SERVICE_SOURCE"')
    assert exists_pos < verify_pos, "missing-unit check must precede verification"


def test_service_unit_verifies_with_systemd_analyze():
    if shutil.which("systemd-analyze") is None:
        pytest.skip("systemd-analyze is not available")

    result = subprocess.run(
        ["systemd-analyze", "verify", str(SERVICE)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_service_rollback_tracks_prior_state():
    text = _script_text()
    for marker in (
        "HAD_UNIT",
        "PRESERVED_UNIT",
        "UNIT_INSTALLED",
        "ENABLE_ATTEMPTED",
        "PRIOR_ENABLED",
    ):
        assert marker in text, f"missing rollback state marker: {marker}"


def test_rollback_never_disables_a_previously_enabled_service():
    text = _script_text()
    guard = (
        'if [[ "${ENABLE_ATTEMPTED:-false}" == "true" ]]; then'
        '\n        case "${PRIOR_ENABLED_STATE:-unknown}" in'
        '\n            enabled)'
        '\n                # Was already enabled before our change; no action needed.'
        '\n                log_info "Rollback: service was already enabled; no change to enablement."'
        '\n                ;;'
    )
    assert guard in text
    assert 'disabled)' in text
    assert text.count("systemctl disable") == 1


def test_rollback_restores_unit_and_reloads_systemd():
    text = _script_text()
    assert 'cp "$PRESERVED_UNIT" "$SERVICE_FILE"' in text
    assert 'rm -f "$SERVICE_FILE"' in text
    assert (
        "Rollback: failed to reload systemd after restoring unit state" in text
    )


def test_rollback_failures_are_reported():
    text = _script_text()
    assert "Rollback incomplete" in text

#!/usr/bin/env bash
# AppArmor profile deployment script for AI-Agent-Platform
# Idempotent: safe to run multiple times.
# Usage: sudo ./deploy/apparmor.sh [--install-service]
# Requires: apparmor-utils, apparmor kernel module loaded

set -euo pipefail

PROFILE_SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../app/sandbox/apparmor-profile"
PROFILE_DEST="/etc/apparmor.d/docker-sandbox"
PROFILE_NAME="docker-sandbox"
# Backups must NOT live in /etc/apparmor.d: apparmor.service (and
# `apparmor_parser <dir>`) loads every file there except a fixed list of
# packaging suffixes, so a "docker-sandbox.backup.<ts>" file would be parsed
# as a second, stale definition of the same profile at the next boot/reload.
BACKUP_DIR="/var/backups/ai-agent-platform/apparmor"
BACKUP_FILE=""
PROFILE_FILE_CHANGED=false
HAD_PROFILE_FILE=false
SERVICE_FILE="/etc/systemd/system/apparmor-docker-sandbox.service"
SERVICE_SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/apparmor-load.service"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

log_info() { echo -e "${GREEN}[INFO]${NC} $*"; }
log_warn() { echo -e "${YELLOW}[WARN]${NC} $*"; }
log_error() { echo -e "${RED}[ERROR]${NC} $*"; }

# Check if running as root
if [[ $EUID -ne 0 ]]; then
    log_error "This script must be run as root (use sudo)"
    exit 1
fi

INSTALL_SERVICE=false
if [[ "${1:-}" == "--install-service" ]]; then
    INSTALL_SERVICE=true
fi

# Check AppArmor kernel support
if [[ ! -f /sys/module/apparmor/parameters/enabled ]]; then
    log_error "AppArmor kernel module not loaded"
    exit 1
fi

if [[ "$(cat /sys/module/apparmor/parameters/enabled)" != "Y" ]]; then
    log_error "AppArmor is not enabled (check /sys/module/apparmor/parameters/enabled)"
    exit 1
fi

log_info "AppArmor kernel module is loaded and enabled"

# Check for apparmor_parser
if ! command -v apparmor_parser &> /dev/null; then
    log_error "apparmor_parser not found. Install apparmor-utils package."
    exit 1
fi

log_info "apparmor_parser found: $(apparmor_parser --version | head -1)"

# Verify source profile exists
if [[ ! -f "$PROFILE_SOURCE" ]]; then
    log_error "Source profile not found at $PROFILE_SOURCE"
    exit 1
fi

log_info "Source profile: $PROFILE_SOURCE"

# ---------------------------------------------------------------------------
# Helper: verify profile state truthfully.
# Returns:
#   enforced       - inventory readable, entry exists, status is "(enforce)"
#   present:<st>   - inventory readable, entry exists, status is not "(enforce)"
#   absent         - inventory readable, no matching entry
#   unreadable     - inventory not readable (permission/IO error)
# The optional second argument overrides the profiles inventory path for
# testing; the default is the live kernel inventory.
# ---------------------------------------------------------------------------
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

# ---------------------------------------------------------------------------
# Helper: restore kernel profile state to the pre-attempt state.
# Returns 0 only when restore succeeds AND final kernel state is verified:
#   - enforced  : a backup existed and prior profile is enforce
#   - absent    : no backup existed and docker-sandbox is absent
# Returns 1 if unload/restore fails or final state cannot be confirmed.
# ---------------------------------------------------------------------------
_rollback_kernel_state() {
    local unload_output unload_exit restore_output restore_exit state

    # Restore prior kernel state from backup, if one exists. `-r` replaces the
    # loaded definition in place, so there is no window in which the profile
    # is unloaded and confined tasks would lose their confinement.
    if [[ -n "${BACKUP_FILE:-}" && -f "$BACKUP_FILE" ]]; then
        restore_output=$(apparmor_parser -r "$BACKUP_FILE" 2>&1)
        restore_exit=$?
        if [[ $restore_exit -ne 0 ]]; then
            log_error "ROLLBACK FAILED: could not restore '$BACKUP_FILE': $restore_output"
            return 1
        fi
        state=$(verify_profile_state docker-sandbox "${PROFILES_FILE:-/sys/kernel/security/apparmor/profiles}")
        case "$state" in
            enforced)
                log_info "Rollback verified: docker-sandbox is enforced"
                return 0
                ;;
            *)
                log_warn "Rollback state is '$state' (expected enforced); not verified."
                return 1
                ;;
        esac
    fi

    # No backup: nothing to restore, so the profile we attempted to load must
    # not stay in the kernel. Skip the unload when it is already absent
    # (`apparmor_parser -R` fails for a profile that is not loaded).
    state=$(verify_profile_state docker-sandbox "${PROFILES_FILE:-/sys/kernel/security/apparmor/profiles}")
    if [[ "$state" != "absent" ]]; then
        # `apparmor_parser -R` takes a profile *file* (it parses the definition
        # to learn which names to remove), never a bare profile name.
        unload_output=$(apparmor_parser -R "$PROFILE_SOURCE" 2>&1)
        unload_exit=$?
        if [[ $unload_exit -ne 0 ]]; then
            log_error "ROLLBACK FAILED: could not unload '$PROFILE_NAME': $unload_output"
            return 1
        fi
    fi

    # Confirm docker-sandbox absent.
    state=$(verify_profile_state docker-sandbox "${PROFILES_FILE:-/sys/kernel/security/apparmor/profiles}")
    case "$state" in
        absent)
            log_info "Rollback verified: docker-sandbox absent (no prior profile)."
            return 0
            ;;
        *)
            log_warn "Rollback state is '$state' (expected absent); not verified."
            return 1
            ;;
    esac
}

# ---------------------------------------------------------------------------
# Helper: restore the on-disk profile to its pre-attempt content.
# Only acts when this invocation replaced or created $PROFILE_DEST, so a
# failed deployment cannot leave an unverified profile behind for the next
# boot. Returns 1 if the file could not be restored.
# ---------------------------------------------------------------------------
_rollback_profile_file() {
    local tmp_restore
    if [[ "${PROFILE_FILE_CHANGED:-false}" != "true" ]]; then
        return 0
    fi
    if [[ "${HAD_PROFILE_FILE:-false}" == "true" ]]; then
        if [[ -z "${BACKUP_FILE:-}" || ! -f "$BACKUP_FILE" ]]; then
            log_error "ROLLBACK FAILED: backup of $PROFILE_DEST is missing"
            return 1
        fi
        tmp_restore="${PROFILE_DEST}.tmp.$$"
        if ! cp "$BACKUP_FILE" "$tmp_restore" \
            || ! chmod 644 "$tmp_restore" \
            || ! mv -f "$tmp_restore" "$PROFILE_DEST"; then
            rm -f "$tmp_restore"
            log_error "ROLLBACK FAILED: could not restore $PROFILE_DEST from $BACKUP_FILE"
            return 1
        fi
        log_info "Rollback: restored $PROFILE_DEST from $BACKUP_FILE"
    else
        if ! rm -f "$PROFILE_DEST"; then
            log_error "ROLLBACK FAILED: could not remove $PROFILE_DEST"
            return 1
        fi
        log_info "Rollback: removed newly installed $PROFILE_DEST"
    fi
    return 0
}

# ---------------------------------------------------------------------------
# Helper: full profile rollback (on-disk file, then kernel state) + report.
# Always returns; the caller exits non-zero.
# ---------------------------------------------------------------------------
_rollback_profile_deploy() {
    local file_ok=true
    if ! _rollback_profile_file; then
        file_ok=false
    fi
    if ! _rollback_kernel_state || [[ "$file_ok" != "true" ]]; then
        log_error "ROLLBACK INCOMPLETE: kernel state may be inconsistent."
    else
        log_warn "ROLLBACK OK: kernel state restored to pre-attempt."
    fi
}

# ---------------------------------------------------------------------------
# Helper: roll back systemd unit file and enablement state.
# Undo enablement, restore/remove the unit file, daemon-reload, then verify.
# Mutually exclusive invariants: pre-existing unit is preserved; newly created
# unit is removed. Verify the resulting state rather than relying only on
# command exit codes.
# State variables set by the install block: HAD_UNIT, PRESERVED_UNIT,
# UNIT_INSTALLED, PRIOR_ENABLED, ENABLE_ATTEMPTED.
# ---------------------------------------------------------------------------
rollback_service_install() {
    local failed=0

    # Restore original enablement state; change only if this invocation changed it.
    # This runs before the unit file is restored/removed so that `systemctl
    # disable` still sees the unit this run enabled (required when the unit is
    # about to be removed again because it did not exist before).
    if [[ "${ENABLE_ATTEMPTED:-false}" == "true" ]]; then
        case "${PRIOR_ENABLED_STATE:-unknown}" in
            enabled)
                # Was already enabled before our change; no action needed.
                log_info "Rollback: service was already enabled; no change to enablement."
                ;;
            disabled|not-found)
                # We enabled a service that was disabled, or that did not
                # exist at all (fresh host); undo the enablement. 'not-found'
                # is only a valid prior state when no unit file pre-existed.
                if [[ "${PRIOR_ENABLED_STATE}" == "not-found" && "${HAD_UNIT:-false}" == "true" ]]; then
                    log_error "Rollback: prior state 'not-found' contradicts a pre-existing unit file; leaving service enablement unchanged"
                    failed=1
                elif ! systemctl disable apparmor-docker-sandbox.service; then
                    log_error "Rollback: failed to disable service enabled by this run"
                    failed=1
                fi
                ;;
            *)
                # static, masked, unknown: cannot safely restore
                log_error "Rollback: cannot determine prior enablement state ('${PRIOR_ENABLED_STATE:-unknown}'); leaving service enablement unchanged"
                failed=1
                ;;
        esac
    fi

    # Restore pre-existing unit file (mutually exclusive with removing a new unit).
    if [[ "${HAD_UNIT:-false}" == "true" ]]; then
        if [[ -n "${PRESERVED_UNIT:-}" && -f "${PRESERVED_UNIT}" ]]; then
            if ! cp "$PRESERVED_UNIT" "$SERVICE_FILE"; then
                log_error "Rollback: failed to restore unit file from $PRESERVED_UNIT"
                failed=1
            fi
        else
            log_error "Rollback: preserved unit file is missing; cannot restore original unit"
            failed=1
        fi
    elif [[ "${UNIT_INSTALLED:-false}" == "true" ]]; then
        if ! rm -f "$SERVICE_FILE"; then
            log_error "Rollback: failed to remove unit file $SERVICE_FILE"
            failed=1
        fi
    fi

    # Then make systemd reflect restored/removed state.
    if ! systemctl daemon-reload; then
        log_error "Rollback: failed to reload systemd after restoring unit state"
        failed=1
    fi

    if [[ "${ENABLE_ATTEMPTED:-false}" == "true" ]]; then
        # Post-rollback verification: confirm the final state matches the original state.
        # Preserve both stdout and exit status separately; never substitute the
        # original state when the query fails.  ``disabled`` may print with a
        # nonzero exit status, so stdout is authoritative for that state.
        POST_RESTORE_STATE=""
        QUERY_EXIT=0
        POST_RESTORE_STATE=$(systemctl is-enabled apparmor-docker-sandbox.service 2>/dev/null) || QUERY_EXIT=$?

        # An empty result means the query could not read unit state at all.
        if [[ -z "${POST_RESTORE_STATE}" ]]; then
            log_error "Rollback: final state query produced no output; rollback incomplete."
            failed=1
        else
            case "${PRIOR_ENABLED_STATE:-unknown}" in
                enabled)
                    # 'enabled' must be reported with exit 0.
                    if [[ "${QUERY_EXIT}" -ne 0 || "${POST_RESTORE_STATE}" != "enabled" ]]; then
                        log_error "Rollback: expected state '${PRIOR_ENABLED_STATE}' but query exited ${QUERY_EXIT} with '${POST_RESTORE_STATE}'; rollback incomplete."
                        failed=1
                    fi
                    ;;
                disabled)
                    # 'disabled' must be reported with exit code 1 per systemd
                    # is-enabled semantics (exit > 0 for disabled; 1 is the
                    # typical value on this system).  Exit 0 is contradictory.
                    # Other non-zero codes (e.g. 127 command-not-found) are
                    # unexpected and must be rejected as command failures.
                    if [[ "${QUERY_EXIT}" -ne 1 || "${POST_RESTORE_STATE}" != "disabled" ]]; then
                        log_error "Rollback: expected state '${PRIOR_ENABLED_STATE}' but query exited ${QUERY_EXIT} with '${POST_RESTORE_STATE}'; rollback incomplete."
                        failed=1
                    fi
                    ;;
                not-found)
                    # Fresh-host case: the unit must be gone again. systemd
                    # reports 'not-found' with exit 4 for an absent unit.
                    if [[ "${HAD_UNIT:-false}" == "true" || "${QUERY_EXIT}" -ne 4 || "${POST_RESTORE_STATE}" != "not-found" || -e "$SERVICE_FILE" ]]; then
                        log_error "Rollback: expected state '${PRIOR_ENABLED_STATE}' but query exited ${QUERY_EXIT} with '${POST_RESTORE_STATE}'; rollback incomplete."
                        failed=1
                    fi
                    ;;
                *)
                    # static, masked, unknown: cannot reliably verify
                    log_error "Rollback: cannot verify final enablement state ('${PRIOR_ENABLED_STATE}'); rollback incomplete."
                    failed=1
                    ;;
            esac
        fi
    fi

    if [[ $failed -ne 0 ]]; then
        log_error "Rollback incomplete: unit state restoration incomplete — operator intervention required"
        return 1
    fi
    log_info "Rollback: service unit and enablement state restored"
    return 0
}

# ---------------------------------------------------------------------------
# Helper: single failure handler for install-service workflow.
# Rolls back once, reports status, exits non-zero. Deployment failure and
# rollback result are reported separately.
# ---------------------------------------------------------------------------
_handle_install_failure() {
    local rb_state
    if rollback_service_install; then
        rb_state="ROLLBACK OK"
    else
        rb_state="ROLLBACK INCOMPLETE"
    fi
    log_error "Install-service failed; ${rb_state}."
    exit 1
}

# ---------------------------------------------------------------------------
# Validate profile syntax before installing.
# Use -Q (skip-kernel-load) and -K (skip-cache) to validate pure syntax
# without touching the kernel cache. This distinguishes parser/environment
# errors (cache permission issues) from genuine syntax errors.
# ---------------------------------------------------------------------------
log_info "Validating profile syntax..."
if ! apparmor_parser -Q -K "$PROFILE_SOURCE" 2>/dev/null; then
    log_error "Profile syntax validation failed"
    apparmor_parser -Q -K "$PROFILE_SOURCE" 2>&1 || true
    exit 1
fi
log_info "Profile syntax OK"

# ---------------------------------------------------------------------------
# Check if profile is already up to date on disk.
# ---------------------------------------------------------------------------
if cmp -s "$PROFILE_SOURCE" "$PROFILE_DEST" 2>/dev/null; then
    log_info "Profile already up to date at $PROFILE_DEST"
    case "$(verify_profile_state "$PROFILE_NAME")" in
        enforced)
            log_info "Profile '$PROFILE_NAME' already loaded and enforced."
            ;;
        *)
            # On-disk file is current but the kernel does not enforce it
            # (never loaded, unloaded, or complain mode). Fall through to the
            # reload below, which is verified and fails closed.
            log_warn "Profile '$PROFILE_NAME' is on disk but not enforced; reloading."
            ;;
    esac
else
    # Backup existing profile outside /etc/apparmor.d, root-only, never
    # overwriting an earlier backup.
    if [[ -f "$PROFILE_DEST" ]]; then
        HAD_PROFILE_FILE=true
        install -d -m 0700 -o root -g root "$BACKUP_DIR"
        BACKUP_FILE="$BACKUP_DIR/${PROFILE_NAME}.$(date +%Y%m%dT%H%M%S).$$"
        if [[ -e "$BACKUP_FILE" ]]; then
            log_error "Backup path $BACKUP_FILE already exists; refusing to overwrite"
            exit 1
        fi
        log_info "Backing up existing profile to $BACKUP_FILE"
        cp "$PROFILE_DEST" "$BACKUP_FILE"
        chmod 600 "$BACKUP_FILE"
        if ! cmp -s "$PROFILE_DEST" "$BACKUP_FILE"; then
            log_error "Backup verification failed for $BACKUP_FILE; aborting before any change"
            exit 1
        fi
    fi

    # Install profile to /etc/apparmor.d/ atomically
    log_info "Installing profile to $PROFILE_DEST"
    tmp_install="${PROFILE_DEST}.tmp.$$"
    trap 'rm -f "$tmp_install"' EXIT
    cp "$PROFILE_SOURCE" "$tmp_install"
    chmod 644 "$tmp_install"
    chown root:root "$tmp_install"
    mv -f "$tmp_install" "$PROFILE_DEST"
    trap - EXIT
    PROFILE_FILE_CHANGED=true
    log_info "Profile copied to $PROFILE_DEST"
fi

# ---------------------------------------------------------------------------
# Load/reload the profile using narrow reload (apparmor_parser -r).
# This is safer than restarting the entire apparmor service which could
# disrupt other profiles. Note: apparmor_parser -r operates on the kernel
# module directly and does not require the apparmor.service systemd unit to be
# running, but it does require the AppArmor kernel module to be loaded and
# enabled (verified earlier in this script).
# ---------------------------------------------------------------------------
log_info "Loading AppArmor profile '$PROFILE_NAME'..."
set +e
LOAD_OUTPUT=$(apparmor_parser -r "$PROFILE_DEST" 2>&1)
LOAD_EXIT=$?
set -e
if [[ $LOAD_EXIT -ne 0 ]]; then
    log_error "Failed to load profile"
    echo "$LOAD_OUTPUT" >&2
    _rollback_profile_deploy
    exit 1
fi
log_info "Profile loaded successfully"

# Verify profile is loaded and enforced
log_info "Verifying profile is loaded..."
case "$(verify_profile_state "$PROFILE_NAME")" in
    enforced)
        log_info "Profile '$PROFILE_NAME' is loaded and ENFORCED."
        ;;
    *)
        log_error "Profile '$PROFILE_NAME' loaded but NOT enforced (state: $(verify_profile_state "$PROFILE_NAME"))."
        log_error "Deployment must fail closed: profile must be in enforce mode."
        _rollback_profile_deploy
        exit 1
        ;;
esac

# Verify profile syntax once more after loading
log_info "Final syntax validation..."
if apparmor_parser -Q -K "$PROFILE_DEST" 2>/dev/null; then
    log_info "Installed profile syntax OK"
else
    log_error "Installed profile syntax validation failed."
    _rollback_profile_deploy
    exit 1
fi

log_info "Final syntax OK."

# ---------------------------------------------------------------------------
# Install systemd service for persistent loading across reboots
# Requirement 6: validate the unit, preserve any existing unit, and roll back
# cleanly if installation or startup fails.
# ---------------------------------------------------------------------------
if [[ "$INSTALL_SERVICE" == "true" ]]; then
    log_info "Installing systemd service for persistent AppArmor profile loading..."

    # Validate the source unit before any host change. systemd-analyze verify
    # works for unit files that are not installed yet (unlike list-unit-files).
    if [[ ! -f "$SERVICE_SOURCE" ]]; then
        log_error "Service source file not found at $SERVICE_SOURCE"
        exit 1
    fi
    if ! systemd-analyze verify "$SERVICE_SOURCE"; then
        log_error "Service unit source $SERVICE_SOURCE failed systemd-analyze verification"
        exit 1
    fi

    # Record prior state so rollback can restore it exactly.
    HAD_UNIT=false
    PRESERVED_UNIT=""
    UNIT_INSTALLED=false
    ENABLE_ATTEMPTED=false
    PRIOR_ENABLED_STATE=""

    # Record prior enablement state (non-mutating).
    # Preserve both stdout and exit status separately; never substitute the
    # original state when the query fails.  Per systemd is-enabled semantics:
    #   enabled   → exit 0
    #   disabled  → exit > 0 (typically 1)
    #   static    → exit 0
    #   masked    → exit > 0
    #   not-found → exit 4
    PRIOR_ENABLED_STATE=""
    PRIOR_QUERY_EXIT=0
    PRIOR_ENABLED_STATE=$(systemctl is-enabled apparmor-docker-sandbox.service 2>/dev/null) || PRIOR_QUERY_EXIT=$?

    # Empty output means the query could not read unit state at all.
    if [[ -z "${PRIOR_ENABLED_STATE}" ]]; then
        PRIOR_ENABLED_STATE="unknown"
    fi

    # Validate stdout/exit-status combination per systemd is-enabled semantics.
    # ``enabled`` (exit 0), ``disabled`` (exit 1) and ``not-found`` (exit 4,
    # with no unit file on disk — the first install on a host) are restorable
    # by rollback_service_install().  All other states (static, masked,
    # unknown, unexpected, or a ``not-found`` that contradicts an existing
    # unit file) cannot be safely restored and must abort before any host
    # mutation occurs.
    case "${PRIOR_ENABLED_STATE}" in
        enabled)
            [[ "${PRIOR_QUERY_EXIT}" -eq 0 ]] || PRIOR_ENABLED_STATE="unknown"
            ;;
        disabled)
            [[ "${PRIOR_QUERY_EXIT}" -eq 1 ]] || PRIOR_ENABLED_STATE="unknown"
            ;;
        not-found)
            [[ "${PRIOR_QUERY_EXIT}" -eq 4 && ! -e "$SERVICE_FILE" ]] || PRIOR_ENABLED_STATE="unknown"
            ;;
        *)
            PRIOR_ENABLED_STATE="unknown"
            ;;
    esac

    # Fail closed if the initial state cannot be established reliably.
    # No host mutation may occur until the prior state is known.
    if [[ "${PRIOR_ENABLED_STATE}" == "unknown" ]]; then
        log_error "Install-service aborted: could not determine prior enablement state."
        exit 1
    fi

    if [[ -f "$SERVICE_FILE" ]]; then
        HAD_UNIT=true
        PRESERVED_UNIT="${SERVICE_FILE}.backup.$(date +%s)"
        log_info "Preserving existing service unit to $PRESERVED_UNIT"
        if ! cp "$SERVICE_FILE" "$PRESERVED_UNIT" || ! chmod 644 "$PRESERVED_UNIT"; then
            log_error "Failed to preserve existing service unit; aborting before installation"
            exit 1
        fi
    fi

    # Install the unit atomically.
    UNIT_INSTALLED=true
    if ! cp "$SERVICE_SOURCE" "$SERVICE_FILE"; then
        log_error "Failed to install service file to $SERVICE_FILE"
        _handle_install_failure
    fi
    if ! chmod 644 "$SERVICE_FILE"; then
        log_error "Failed to set permissions on $SERVICE_FILE"
        _handle_install_failure
    fi
    log_info "Service file installed to $SERVICE_FILE"

    if ! systemctl daemon-reload; then
        log_error "systemd daemon-reload failed after unit installation"
        _handle_install_failure
    fi
    log_info "Systemd daemon reloaded"

    # Enable the service; track that enablement was attempted for rollback.
    ENABLE_ATTEMPTED=true
    if systemctl enable apparmor-docker-sandbox.service; then
        log_info "Service enabled for automatic startup"
    else
        log_error "Service enable failed"
        _handle_install_failure
    fi

    if ! systemctl restart apparmor-docker-sandbox.service; then
        log_error "Service restart failed"
        _handle_install_failure
    fi
    log_info "Service started"

    # Verify service status
    if systemctl is-active --quiet apparmor-docker-sandbox.service; then
        log_info "systemd service is active"
    else
        log_error "systemd service failed to start"
        systemctl status apparmor-docker-sandbox.service --no-pager || true
        _handle_install_failure
    fi
fi

# Success: profile is loaded and enforced (verified above). Emit acceptance
# only when enforce-mode verification has truly succeeded.
if [[ "$(verify_profile_state "$PROFILE_NAME")" != "enforced" ]]; then
    log_error "Verification failed - no profile enforcement confirmed"
    exit 1
fi

log_info "AppArmor profile '$PROFILE_NAME' successfully deployed and enforced"
echo "Deployment successful!"
echo "Profile: $PROFILE_NAME (enforce)"
echo "Location: $PROFILE_DEST"
echo "=========================================="

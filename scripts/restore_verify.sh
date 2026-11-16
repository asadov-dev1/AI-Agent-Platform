#!/usr/bin/env bash
# Kept for compatibility: proves a backup is restorable WITHOUT touching the live
# database (restores into a scratch database, counts tables/users, drops it).
# Handles both encrypted (.dump.enc, needs BACKUP_KEY_FILE) and legacy plain dumps.
# Usage: scripts/restore_verify.sh path/to/aiagent_X.dump[.enc]
exec "$(dirname "$0")/restore.sh" verify "${1:?usage: restore_verify.sh <dump>}"

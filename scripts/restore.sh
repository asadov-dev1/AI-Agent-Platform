#!/usr/bin/env bash
# Restore automation for encrypted backups produced by scripts/backup.sh.
#
#   scripts/restore.sh verify  <set-or-dump>                 prove restorability in a scratch DB (default; safe)
#   scripts/restore.sh database <set-or-dump> <new_db_name>  restore into a NEW database (never overwrites)
#   scripts/restore.sh files   <set-or-dump> <new_directory> unpack uploaded files into an EMPTY directory
#
# <set-or-dump> is the backup set path without extension (…/aiagent_20261116T010000Z),
# its .manifest.json, or the .dump/.dump.enc file itself. BACKUP_KEY_FILE is required
# for .enc sets. Integrity first: the sha256 and the AES-GCM authentication tag are
# checked before anything is restored.
#
# These commands deliberately cannot replace a live database. Cutting over to a
# restored database (and the full disaster-recovery sequence) is a reviewed manual
# step: docs/OPERATIONS.md "Disaster recovery".
set -euo pipefail
cd "$(dirname "$0")/.."
MODE="${1:?usage: restore.sh verify|database|files <set> [target]}"; SET_ARG="${2:?backup set required}"; TARGET="${3:-}"
DB_EXEC="${DB_EXEC:-docker compose exec -T postgres}"
PY="${BACKUP_PYTHON:-$( [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3 )}"
BASE="${SET_ARG%.manifest.json}"; BASE="${BASE%.sha256}"; BASE="${BASE%.enc}"; BASE="${BASE%.files.tar.gz}"; BASE="${BASE%.dump}"
DUMP="$BASE.dump"; FILES="$BASE.files.tar.gz"; DECRYPT=(cat)
if [ -f "$DUMP.enc" ]; then
  DUMP="$DUMP.enc"; FILES="$FILES.enc"
  [ -n "${BACKUP_KEY_FILE:-}" ] || { echo "restore: BACKUP_KEY_FILE is required for an encrypted backup" >&2; exit 2; }
  DECRYPT=("$PY" -m app.maintenance.backup_crypt decrypt --key-file "$BACKUP_KEY_FILE")
fi
[ -f "$DUMP" ] || { echo "restore: no dump found for $SET_ARG" >&2; exit 2; }
check_sha() { [ -f "$1.sha256" ] && ( cd "$(dirname "$1")" && sha256sum -c "$(basename "$1").sha256" >/dev/null ) && echo "  sha256 ok: $(basename "$1")" || { echo "restore: checksum FAILED or missing for $1" >&2; exit 1; }; }
valid_name() { [[ "$1" =~ ^[a-z][a-z0-9_]{0,62}$ ]] || { echo "restore: invalid database name (lowercase letters, digits, _)" >&2; exit 2; }; }
psql_admin() { $DB_EXEC sh -c "psql -U \"\$POSTGRES_USER\" -d postgres -v ON_ERROR_STOP=1 $*"; }

check_sha "$DUMP"
case "$MODE" in
  verify)
    SCRATCH="aiagent_restore_verify_$$"
    psql_admin "-c 'CREATE DATABASE $SCRATCH'"
    trap 'psql_admin "-c \"DROP DATABASE IF EXISTS '"$SCRATCH"'\"" >/dev/null' EXIT
    "${DECRYPT[@]}" < "$DUMP" | $DB_EXEC sh -c "pg_restore -U \"\$POSTGRES_USER\" -d $SCRATCH --no-owner --exit-on-error"
    $DB_EXEC sh -c "psql -U \"\$POSTGRES_USER\" -d $SCRATCH -Atc \"select 'tables='||count(*) from information_schema.tables where table_schema='public'; select 'alembic='||version_num from alembic_version; select 'users='||count(*) from users\""
    echo "restore verified (scratch database dropped)";;
  database)
    valid_name "$TARGET"
    EXISTS=$(psql_admin "-Atc \"select 1 from pg_database where datname='$TARGET'\"" | tr -d '\r')
    [ -z "$EXISTS" ] || { echo "restore: database '$TARGET' already exists; refusing to overwrite" >&2; exit 1; }
    psql_admin "-c 'CREATE DATABASE $TARGET'"
    "${DECRYPT[@]}" < "$DUMP" | $DB_EXEC sh -c "pg_restore -U \"\$POSTGRES_USER\" -d $TARGET --no-owner --exit-on-error"
    echo "restored into NEW database '$TARGET'. Point DATABASE_URL at it only after reviewing docs/OPERATIONS.md (Disaster recovery).";;
  files)
    [ -f "$FILES" ] || { echo "restore: this set has no files archive" >&2; exit 2; }
    [ -n "$TARGET" ] || { echo "restore: target directory required" >&2; exit 2; }
    mkdir -p "$TARGET"; [ -z "$(ls -A "$TARGET")" ] || { echo "restore: target directory is not empty; refusing" >&2; exit 1; }
    check_sha "$FILES"
    "${DECRYPT[@]}" < "$FILES" | tar -xzf - -C "$TARGET" --no-same-owner --no-same-permissions
    echo "files restored into $TARGET";;
  *) echo "usage: restore.sh verify|database|files <set> [target]" >&2; exit 2;;
esac

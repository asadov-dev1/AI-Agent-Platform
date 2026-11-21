#!/usr/bin/env bash
# Encrypted, verified, retention-managed backup of the platform's durable state:
#   * PostgreSQL (custom-format dump, includes pgvector data)
#   * the uploaded-files volume (tar)  [skipped with BACKUP_SKIP_FILES=1, e.g. S3 storage]
# Redis is NOT backed up: it holds only ephemeral state (rate limits, token
# revocation, the Celery broker) -- see ARCHITECTURE.md "durable vs ephemeral".
#
# Usage: BACKUP_KEY_FILE=/path/to/backup.key scripts/backup.sh [backup_dir]   (default ./backups)
#
#   BACKUP_KEY_FILE        (required) passphrase file, mode 600; create with
#                          `python -m app.maintenance.backup_crypt genkey PATH`.
#                          Keep a copy OFFLINE: without it backups are unrecoverable.
#   BACKUP_ALLOW_UNENCRYPTED=1   development only; refuses when ENVIRONMENT=production
#   BACKUP_RETENTION_DAYS  delete backup sets older than this (default 14)
#   BACKUP_MIN_KEEP        ...but always keep at least this many newest sets (default 3)
#   BACKUP_SKIP_FILES=1    database only
#   DB_EXEC                how to run a command in the Postgres container
#                          (default "docker compose exec -T postgres")
#
# Pipeline: pg_dump | encrypt > file.enc  -- plaintext never touches disk. Each set is
# verified before it counts: the encrypted stream is authenticated AND the decrypted
# dump's table of contents is read by pg_restore. Only a verified set updates
# backup_status.json (read by the platform's backup_stale alert), prunes old sets,
# and exits 0. Any failure removes the partial set and exits non-zero.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT="${1:-./backups}"; mkdir -p "$OUT"; OUT="$(cd "$OUT" && pwd)"
TS=$(date -u +%Y%m%dT%H%M%SZ)
DB_EXEC="${DB_EXEC:-docker compose exec -T postgres}"
PY="${BACKUP_PYTHON:-$( [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3 )}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"; MIN_KEEP="${BACKUP_MIN_KEEP:-3}"
PROJECT="${COMPOSE_PROJECT_NAME:-$(basename "$PWD" | tr '[:upper:]' '[:lower:]')}"

ENCRYPT=(cat); DECRYPT=(cat); EXT=""
if [ -n "${BACKUP_KEY_FILE:-}" ]; then
  [ -f "$BACKUP_KEY_FILE" ] || { echo "backup: key file not found" >&2; exit 2; }
  ENCRYPT=("$PY" -m app.maintenance.backup_crypt encrypt --key-file "$BACKUP_KEY_FILE")
  DECRYPT=("$PY" -m app.maintenance.backup_crypt decrypt --key-file "$BACKUP_KEY_FILE")
  EXT=".enc"; ENCRYPTED=true
  KEY_ID="$("$PY" -m app.maintenance.backup_crypt keyid --key-file "$BACKUP_KEY_FILE")"
elif [ "${BACKUP_ALLOW_UNENCRYPTED:-0}" = "1" ] && [ "${ENVIRONMENT:-development}" != "production" ]; then
  echo "backup: WARNING writing UNENCRYPTED backup (development only)" >&2; ENCRYPTED=false; KEY_ID=""
else
  echo "backup: BACKUP_KEY_FILE is required (set BACKUP_ALLOW_UNENCRYPTED=1 for development only)" >&2; exit 2
fi

SET="$OUT/aiagent_${TS}"
DUMP="${SET}.dump${EXT}"; FILES="${SET}.files.tar.gz${EXT}"
# Never reuse a set name: the failure cleanup below deletes ITS OWN set, and must
# not be able to delete a finished one created in the same second.
if compgen -G "${SET}.*" > /dev/null; then echo "backup: a set named $(basename "$SET") already exists; retry in a second" >&2; exit 2; fi
cleanup_partial() { rm -f "$DUMP" "$FILES" "$DUMP.sha256" "$FILES.sha256" "$SET.manifest.json"; }
trap 'rc=$?; if [ $rc -ne 0 ]; then echo "backup FAILED (rc=$rc); partial set removed" >&2; cleanup_partial; fi' EXIT
umask 077

# 1. database
$DB_EXEC sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' | "${ENCRYPT[@]}" > "$DUMP"
# 2. verify: authenticate + decrypt + parse the dump's TOC (fails on any corruption)
"${DECRYPT[@]}" < "$DUMP" | $DB_EXEC pg_restore --list > /dev/null
ALEMBIC=$($DB_EXEC sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "select version_num from alembic_version"' | tr -d '\r')
( cd "$OUT" && sha256sum "$(basename "$DUMP")" > "$(basename "$DUMP").sha256" )
ARTIFACTS=1; FILES_JSON=null
# 3. uploaded files
if [ "${BACKUP_SKIP_FILES:-0}" != "1" ]; then
  docker run --rm -v "${PROJECT}_file_data:/data:ro" alpine sh -c 'tar -czf - -C /data .' | "${ENCRYPT[@]}" > "$FILES"
  "${DECRYPT[@]}" < "$FILES" | tar -tzf - > /dev/null     # authentic + a readable archive
  ( cd "$OUT" && sha256sum "$(basename "$FILES")" > "$(basename "$FILES").sha256" ); ARTIFACTS=2
  FILES_JSON="\"$(basename "$FILES")\""
fi
# 4. manifest + status (only reached when every verification passed)
NOW=$(date +%s)
cat > "$SET.manifest.json" <<JSON
{"created_at_epoch": $NOW, "created_at": "$TS", "encrypted": $ENCRYPTED, "key_id": "$KEY_ID", "alembic_version": "$ALEMBIC",
 "dump": "$(basename "$DUMP")", "dump_bytes": $(stat -c %s "$DUMP"), "dump_sha256": "$(cut -d' ' -f1 "$DUMP.sha256")",
 "files": $FILES_JSON, "format": "AIBK1-aes256gcm-scrypt"}
JSON
printf '{"completed_at_epoch": %s, "verified": true, "encrypted": %s, "artifacts": %s, "set": "%s"}\n' \
  "$NOW" "$ENCRYPTED" "$ARTIFACTS" "aiagent_${TS}" > "$OUT/backup_status.json.tmp"
mv "$OUT/backup_status.json.tmp" "$OUT/backup_status.json"
chmod 600 "$DUMP" "$FILES" "$SET.manifest.json" "$OUT/backup_status.json" 2>/dev/null || true

# 5. retention: by set, oldest first, never below MIN_KEEP, never the set just written
mapfile -t SETS < <(ls -1 "$OUT"/aiagent_*.manifest.json 2>/dev/null | sort)
KEEP_FROM=$(( ${#SETS[@]} - MIN_KEEP ))
CUTOFF=$(( NOW - RETENTION_DAYS * 86400 ))
for i in "${!SETS[@]}"; do
  [ "$i" -lt "$KEEP_FROM" ] || break
  M="${SETS[$i]}"; BASE="${M%.manifest.json}"
  WHEN=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["created_at_epoch"])' "$M" 2>/dev/null || echo "$NOW")
  if [ "$WHEN" -lt "$CUTOFF" ]; then
    rm -f "$BASE".dump* "$BASE".files.tar.gz* "$M"; echo "backup: pruned expired set $(basename "$BASE")"
  fi
done
echo "backup ok: set aiagent_${TS} (encrypted=$ENCRYPTED, verified=true, alembic=$ALEMBIC) in $OUT"

#!/usr/bin/env bash
# Restore automation for backups produced by scripts/backup.sh.
#
#   scripts/restore.sh verify   <set>                     prove restorability in a scratch DB (safe; dropped after)
#   scripts/restore.sh database <set> <new_db_name>       restore into a NEW database (never overwrites)
#   scripts/restore.sh files    <set> <new_directory>     unpack uploaded files into a new/EMPTY directory
#   scripts/restore.sh check-files <db_name> <directory>  every project_files row has its blob, size and sha256
#   scripts/restore.sh stale                              list leftovers of interrupted restores
#   scripts/restore.sh drop-stale <staging_db_name>       drop ONE leftover staging database (marker-checked)
#
# <set> is the backup set path without extension (.../aiagent_20261116T010000Z), its
# .manifest.json, or the .dump/.dump.enc file itself. BACKUP_KEY_FILE is required for
# .enc sets. Integrity first: sha256 (and the AES-GCM tag while decrypting) are checked
# before anything is restored.
#
# Atomicity / ownership (docs/DATABASE_RECOVERY_RUNBOOK.md "Interrupted restores"):
#   * A database restore goes into a staging database with a random name
#     (aiagent_restore_stage_<12 hex>) created by THIS run, tagged with
#     COMMENT 'aiagent-restore-stage:<token>', restored in ONE transaction, and only
#     then renamed to the target. The target name never holds a partial restore.
#   * On any failure or SIGINT/SIGTERM/SIGHUP the staging database is dropped, but
#     only if this run's CREATE DATABASE succeeded AND the comment still carries this
#     run's token. Nothing else is ever dropped. WITH (FORCE) also ends a pg_restore
#     still running inside the container after its client was killed.
#   * Files are unpacked into a mktemp staging directory next to the target (same
#     filesystem) and moved into place with one rename. Only that directory is removed.
#   * A rerun after any failure is deterministic: the target was never created.
#   * SIGKILL / host crash cannot run cleanup: `stale` lists what is left, and
#     `drop-stale` removes a marked staging database.
#
# These commands deliberately cannot replace a live database. Cutting over to a
# restored database is a reviewed manual step: docs/DATABASE_RECOVERY_RUNBOOK.md.
set -euo pipefail
cd "$(dirname "$0")/.."
usage() { sed -n '3,9p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
MODE="${1:-}"; [ -n "$MODE" ] || usage
DB_EXEC="${DB_EXEC:-docker compose exec -T postgres}"
PY="${BACKUP_PYTHON:-$( [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3 )}"
STAGE_PREFIX="aiagent_restore_stage_"; MARK_PREFIX="aiagent-restore-stage:"
KEY_RE='^[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{32}$'   # app/services/file_storage.py new_key()

die() { echo "restore: $*" >&2; exit "${RC:-1}"; }
valid_name() { [[ "$1" =~ ^[a-z][a-z0-9_]{0,62}$ ]] || RC=2 die "invalid database name '$1' (lowercase letters, digits, _)"; }
# SQL goes in on stdin, so no shell quoting is involved; names are validated before use.
sql() { local db="$1"; shift; printf '%s\n' "$*" | $DB_EXEC sh -c "psql -U \"\$POSTGRES_USER\" -d $db -v ON_ERROR_STOP=1 -Atq" | tr -d '\r'; }
db_exists() { [ -n "$(sql postgres "select 1 from pg_database where datname='$1'")" ]; }
db_comment() { sql postgres "select coalesce(shobj_description(oid,'pg_database'),'') from pg_database where datname='$1'"; }

# ---- ownership-tracked cleanup -------------------------------------------------------
STAGE_DB=""; STAGE_TOKEN=""; STAGE_OWNED=0; STAGE_MARKED=0; STAGE_DIR=""; CHILD=""
# Long pipelines run in the background so a signal interrupts `wait` immediately
# (bash defers traps while a foreground command runs).
bg_wait() { "$@" & CHILD=$!; local r=0; wait "$CHILD" || r=$?; CHILD=""; return "$r"; }
kill_tree() { local c; for c in $(pgrep -P "$1" 2>/dev/null); do kill_tree "$c"; done; kill -TERM "$1" 2>/dev/null || true; }
cleanup() {
  local rc=$?
  trap - EXIT INT TERM HUP
  if [ -n "$CHILD" ]; then kill_tree "$CHILD"; wait "$CHILD" 2>/dev/null || true; fi
  if [ "$STAGE_OWNED" = 1 ] && [ -n "$STAGE_DB" ]; then
    # Ours = our CREATE succeeded AND (the comment is our token, OR our COMMENT never
    # succeeded and the database is still unmarked).
    local cmt; cmt="$(db_comment "$STAGE_DB" 2>/dev/null || echo '?')"
    if [ "$cmt" = "$MARK_PREFIX$STAGE_TOKEN" ] || { [ "$STAGE_MARKED" = 0 ] && [ -z "$cmt" ] && db_exists "$STAGE_DB" 2>/dev/null; }; then
      sql postgres "DROP DATABASE IF EXISTS $STAGE_DB WITH (FORCE)" >/dev/null 2>&1 \
        && echo "restore: removed staging database $STAGE_DB" >&2 \
        || echo "restore: WARNING could not drop staging database $STAGE_DB; run: scripts/restore.sh drop-stale $STAGE_DB" >&2
    elif db_exists "$STAGE_DB" 2>/dev/null; then
      echo "restore: WARNING $STAGE_DB no longer carries this run's marker; NOT dropped" >&2
    fi
  fi
  if [ -n "$STAGE_DIR" ] && [ -d "$STAGE_DIR" ]; then rm -rf -- "$STAGE_DIR"; fi
  [ "$rc" = 0 ] || echo "restore FAILED (rc=$rc); target untouched, staging removed" >&2
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT; trap 'exit 143' TERM; trap 'exit 129' HUP

# ---- backup set resolution -----------------------------------------------------------
resolve_set() {
  local base="${1%.manifest.json}"; base="${base%.sha256}"; base="${base%.enc}"; base="${base%.files.tar.gz}"; base="${base%.dump}"
  DUMP="$base.dump"; FILES="$base.files.tar.gz"; DECRYPT=(cat)
  if [ -f "$DUMP.enc" ]; then
    DUMP="$DUMP.enc"; FILES="$FILES.enc"
    [ -n "${BACKUP_KEY_FILE:-}" ] || RC=2 die "BACKUP_KEY_FILE is required for an encrypted backup"
    DECRYPT=("$PY" -m app.maintenance.backup_crypt decrypt --key-file "$BACKUP_KEY_FILE")
    # Sets written since key ids were introduced record which key encrypted them.
    if [ -f "$base.manifest.json" ]; then
      local want have
      want=$("$PY" -c 'import json,sys;print(json.load(open(sys.argv[1])).get("key_id") or "")' "$base.manifest.json")
      if [ -n "$want" ]; then
        have=$("$PY" -m app.maintenance.backup_crypt keyid --key-file "$BACKUP_KEY_FILE") || RC=2 die "cannot read BACKUP_KEY_FILE"
        [ "$want" = "$have" ] || RC=2 die "wrong key: set was encrypted with key id $want, BACKUP_KEY_FILE has key id $have"
      fi
    fi
  fi
  [ -f "$DUMP" ] || RC=2 die "no dump found for $1"
}
check_sha() {
  [ -f "$1.sha256" ] && ( cd "$(dirname "$1")" && sha256sum --quiet -c "$(basename "$1").sha256" >/dev/null 2>&1 ) \
    || die "checksum FAILED or missing for $1"
  echo "  sha256 ok: $(basename "$1")"
}

# ---- database staging ----------------------------------------------------------------
create_stage() {
  STAGE_TOKEN="$(od -An -tx1 -N6 /dev/urandom | tr -d ' \n')"
  STAGE_DB="$STAGE_PREFIX$STAGE_TOKEN"
  sql postgres "CREATE DATABASE $STAGE_DB" >/dev/null   # fails if the name exists: then it is not ours
  STAGE_OWNED=1
  sql postgres "COMMENT ON DATABASE $STAGE_DB IS '$MARK_PREFIX$STAGE_TOKEN'" >/dev/null
  STAGE_MARKED=1
}
pg_restore_stage() {
  # One transaction: either every object and row is restored, or nothing is.
  "${DECRYPT[@]}" < "$DUMP" | $DB_EXEC sh -c "pg_restore -U \"\$POSTGRES_USER\" -d $STAGE_DB --no-owner --exit-on-error --single-transaction"
}
restore_into_stage() {
  bg_wait pg_restore_stage
  [ -n "$(sql "$STAGE_DB" "select version_num from alembic_version")" ] || die "restored database has no alembic revision"
}

case "$MODE" in
  verify)
    resolve_set "${2:?backup set required}"; check_sha "$DUMP"
    create_stage; restore_into_stage
    sql "$STAGE_DB" "select 'tables='||count(*) from information_schema.tables where table_schema='public'; select 'alembic='||version_num from alembic_version; select 'users='||count(*) from users"
    echo "restore verified (scratch database is dropped on exit)";;

  database)
    resolve_set "${2:?backup set required}"; TARGET="${3:-}"; valid_name "$TARGET"
    [[ "$TARGET" != "$STAGE_PREFIX"* ]] || RC=2 die "target may not use the staging prefix"
    ! db_exists "$TARGET" || die "database '$TARGET' already exists; refusing to overwrite"
    check_sha "$DUMP"
    create_stage; restore_into_stage
    # Atomic promotion. Fails (and the stage is dropped) if TARGET appeared meanwhile.
    sql postgres "ALTER DATABASE $STAGE_DB RENAME TO $TARGET" >/dev/null
    STAGE_OWNED=0
    sql postgres "COMMENT ON DATABASE $TARGET IS 'aiagent-restore-complete:$(date -u +%Y%m%dT%H%M%SZ):$(basename "$DUMP")'" >/dev/null
    echo "restored into NEW database '$TARGET'. Point DATABASE_URL at it only after docs/DATABASE_RECOVERY_RUNBOOK.md.";;

  files)
    resolve_set "${2:?backup set required}"; TARGET="${3:-}"
    [ -n "$TARGET" ] || RC=2 die "target directory required"
    [ -f "$FILES" ] || RC=2 die "this set has no files archive"
    if [ -e "$TARGET" ]; then
      [ -d "$TARGET" ] && [ -z "$(ls -A "$TARGET")" ] || die "target exists and is not an empty directory; refusing"
    fi
    check_sha "$FILES"
    PARENT="$(dirname "$TARGET")"; mkdir -p "$PARENT"
    STAGE_DIR="$(mktemp -d "$PARENT/.restore_stage.XXXXXXXX")"
    # Archive member policy: relative paths, no '..', only regular files and directories.
    "${DECRYPT[@]}" < "$FILES" | tar -tvzf - > "$STAGE_DIR/.listing"
    if awk '{t=substr($1,1,1); if (t!="-" && t!="d") bad=1} END{exit !bad}' "$STAGE_DIR/.listing"; then
      die "files archive contains links or special files; refusing"; fi
    "${DECRYPT[@]}" < "$FILES" | tar -tzf - > "$STAGE_DIR/.names"
    if grep -qE '(^/)|(^|/)\.\.(/|$)' "$STAGE_DIR/.names"; then die "files archive contains unsafe paths; refusing"; fi
    rm -f "$STAGE_DIR/.listing" "$STAGE_DIR/.names"
    mkdir "$STAGE_DIR/data"
    extract() { "${DECRYPT[@]}" < "$FILES" | tar -xzf - -C "$STAGE_DIR/data" --no-same-owner --no-same-permissions; }
    bg_wait extract
    # Storage blobs are private to the service account.
    find "$STAGE_DIR/data" -type d -exec chmod 700 {} + ; find "$STAGE_DIR/data" -type f -exec chmod 600 {} +
    if [ -d "$TARGET" ]; then rmdir -- "$TARGET" || die "target became non-empty; refusing"; fi
    mv -T -- "$STAGE_DIR/data" "$TARGET"
    echo "files restored into $TARGET ($(find "$TARGET" -type f | wc -l) files)";;

  check-files)
    DB="${2:-}"; DIR="${3:-}"; valid_name "$DB"; [ -d "$DIR" ] || RC=2 die "directory required"
    WORK="$(mktemp -d)"; STAGE_DIR="$WORK"
    sql "$DB" "select storage_key||' '||size_bytes||' '||sha256 from project_files order by id" > "$WORK/rows"
    ROWS=$(wc -l < "$WORK/rows"); BAD=0
    while read -r key size sum; do
      if ! [[ "$key" =~ $KEY_RE ]]; then echo "  BAD KEY   $key"; BAD=$((BAD+1)); continue; fi
      f="$DIR/$key"
      if [ ! -f "$f" ]; then echo "  MISSING   $key"; BAD=$((BAD+1)); continue; fi
      if [ "$(stat -c %s "$f")" != "$size" ]; then echo "  SIZE      $key"; BAD=$((BAD+1)); continue; fi
      if [ "$(sha256sum "$f" | cut -d' ' -f1)" != "$sum" ]; then echo "  CHECKSUM  $key"; BAD=$((BAD+1)); fi
    done < "$WORK/rows"
    cut -d' ' -f1 "$WORK/rows" | sort > "$WORK/keys"
    ( cd "$DIR" && find . -type f | sed 's|^\./||' | sort ) > "$WORK/blobs"
    ORPHANS=$(comm -13 "$WORK/keys" "$WORK/blobs" | wc -l)
    echo "check-files: rows=$ROWS problems=$BAD orphan_blobs=$ORPHANS (orphans are reported, not fatal)"
    [ "$BAD" = 0 ] || die "$BAD project_files row(s) do not match restored storage";;

  stale)
    echo "staging databases (interrupted restores):"
    sql postgres "select datname||'  '||coalesce(shobj_description(oid,'pg_database'),'(no marker)') from pg_database where datname like '${STAGE_PREFIX}%' order by 1"
    echo "staging directories: look for '.restore_stage.*' next to the intended target directory";;

  drop-stale)
    NAME="${2:-}"; valid_name "$NAME"
    [[ "$NAME" == "$STAGE_PREFIX"* ]] || die "'$NAME' is not a staging database name"
    db_exists "$NAME" || die "no such database"
    [ "$(db_comment "$NAME")" = "$MARK_PREFIX${NAME#"$STAGE_PREFIX"}" ] \
      || die "'$NAME' has no matching restore marker (killed before COMMENT?); inspect and drop manually"
    [ "$(sql postgres "select count(*) from pg_stat_activity where datname='$NAME'")" = 0 ] \
      || die "'$NAME' has active connections (a restore may still be running); refusing"
    sql postgres "DROP DATABASE $NAME" >/dev/null; echo "dropped staging database $NAME";;

  *) usage;;
esac

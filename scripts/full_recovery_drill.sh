#!/usr/bin/env bash
# Full data-recovery drill (database + uploaded files) on DISPOSABLE infrastructure only.
#
#   scripts/full_recovery_drill.sh [--users N] [--files N]
#
# 1. Starts a throwaway source PostgreSQL (pgvector image; --internal network, tmpfs,
#    no published port) and a throwaway "<id>_file_data" volume.
# 2. Migrates the source to Alembic head and seeds it with scripts/drill_seed.py
#    (application ORM + LocalFileStorage), then copies the blobs into the volume.
# 3. Runs the REAL scripts/backup.sh against it, encrypted with a throwaway key.
# 4. Runs scripts/restore_drill.sh on that set: database + files restore, TOC
#    comparison, check-files, permission check, app-level read as uid 1000.
# 5. Negative cases, each of which MUST make the drill fail with a specific reason:
#      a. files archive checksum mismatch      -> "checksum FAILED"
#      b. a blob missing from the backed-up volume -> "MISSING"
#      c. a blob corrupted (same size)         -> "CHECKSUM"
#    (interrupted file restoration is covered by tests/integration/test_restore_script.py)
#
# Never touches the stack's postgres, its file_data volume, or any existing backup.
# Everything it created (containers, network, volumes, key, sets) is removed on exit.
set -euo pipefail
cd "$(dirname "$0")/.."
USERS=20; NFILES=60
while [ $# -gt 0 ]; do case "$1" in
  --users) USERS="$2"; shift 2;; --files) NFILES="$2"; shift 2;;
  *) echo "unknown argument: $1" >&2; exit 2;; esac; done
PY="${DRILL_PYTHON:-$( [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3 )}"
IMAGE="${DRILL_PG_IMAGE:-ai-agent-platform-postgres:16-pgvector}"
ID="aiagent-recovery-drill-$$"; SRC="$ID-src"; VOL="${ID}_file_data"
WORK="$(mktemp -d)"; chmod 700 "$WORK"
pass() { echo "  PASS  $*"; }
fail() { echo "  FAIL  $*" >&2; exit 1; }
cleanup() { docker rm -f "$SRC" >/dev/null 2>&1 || true; docker volume rm "$VOL" >/dev/null 2>&1 || true
            docker network rm "$ID-net" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

echo "== disposable source $SRC"
PW=$("$PY" -c 'import secrets;print(secrets.token_hex(16))')
docker network create --internal --label purpose=recovery-drill "$ID-net" >/dev/null
docker run -d --name "$SRC" --network "$ID-net" --label purpose=recovery-drill \
  -e POSTGRES_USER=aiagent -e POSTGRES_PASSWORD="$PW" -e POSTGRES_DB=drill_src \
  --tmpfs /var/lib/postgresql/data:rw,size=1g "$IMAGE" >/dev/null
for _ in $(seq 1 60); do docker exec "$SRC" psql -U aiagent -d drill_src -Atc 'select 1' >/dev/null 2>&1 && break; sleep 1; done
sleep 2; for _ in $(seq 1 30); do docker exec "$SRC" psql -U aiagent -d drill_src -Atc 'select 1' >/dev/null 2>&1 && break; sleep 1; done
IP=$(docker inspect "$SRC" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
[ -z "$(docker port "$SRC")" ] && pass "source up at $IP, no published port"

export DATABASE_URL="postgresql+asyncpg://aiagent:$PW@$IP:5432/drill_src"
export REDIS_URL="redis://127.0.0.1:1/0" CELERY_BROKER_URL="redis://127.0.0.1:1/1"   # unused
"$PY" -m alembic upgrade head > "$WORK/up.log" 2>&1 || { tail -5 "$WORK/up.log"; fail "migrate source to head"; }
pass "source at head $(docker exec "$SRC" psql -U aiagent -d drill_src -Atc 'select version_num from alembic_version')"
mkdir -m 700 "$WORK/src_files"
"$PY" scripts/drill_seed.py --files-root "$WORK/src_files" --users "$USERS" --files "$NFILES" || fail "seed"
docker volume create --label purpose=recovery-drill "$VOL" >/dev/null
docker run --rm --network none -v "$WORK/src_files:/src:ro" -v "$VOL:/dst" alpine \
  sh -c 'cp -a /src/. /dst/ && chown -R 1000:1000 /dst' || fail "load source volume"
pass "seeded $USERS users, $NFILES files into $VOL"

"$PY" -m app.maintenance.backup_crypt genkey "$WORK/drill.key" >/dev/null
mkdir -m 700 "$WORK/backups"
take_backup() {  # prints the set base path
  sleep 1   # backup.sh refuses two sets in the same second
  DB_EXEC="docker exec -i $SRC" COMPOSE_PROJECT_NAME="$ID" BACKUP_KEY_FILE="$WORK/drill.key" \
    BACKUP_RETENTION_DAYS=3650 scripts/backup.sh "$WORK/backups" > "$WORK/bk.log" 2>&1 \
    || { cat "$WORK/bk.log" >&2; fail "backup.sh"; }
  ls -1t "$WORK/backups"/aiagent_*.manifest.json | head -1 | sed 's/\.manifest\.json$//'
}
export BACKUP_KEY_FILE="$WORK/drill.key"
GOOD=$(take_backup)
[ -f "$GOOD.files.tar.gz.enc" ] && [ -f "$GOOD.dump.enc" ] && pass "backup.sh wrote encrypted set $(basename "$GOOD")"

echo "== positive: full restore drill"
scripts/restore_drill.sh "$GOOD" > "$WORK/drill.log" 2>&1 || { cat "$WORK/drill.log" >&2; fail "restore drill on a good set"; }
sed -n 's/^/    /p' "$WORK/drill.log"
grep -q "rows=$NFILES problems=0" "$WORK/drill.log" || fail "check-files did not cover all $NFILES rows"
grep -q "app-level read as uid 1000: rows=$NFILES bad=0" "$WORK/drill.log" || fail "app-level read did not cover all rows"
pass "database + $NFILES files restored and consistent"

expect_fail() {  # <label> <set> <required text>
  if scripts/restore_drill.sh "$2" > "$WORK/neg.log" 2>&1; then cat "$WORK/neg.log" >&2; fail "$1: drill passed but must fail"; fi
  grep -q -- "$3" "$WORK/neg.log" || { cat "$WORK/neg.log" >&2; fail "$1: failed for the wrong reason (expected '$3')"; }
  pass "$1: drill failed as required ('$3')"
}
echo "== negative cases"
mkdir "$WORK/neg_a"; cp "$GOOD".* "$WORK/neg_a/"; A="$WORK/neg_a/$(basename "$GOOD")"
echo "0000000000000000000000000000000000000000000000000000000000000000  $(basename "$A").files.tar.gz.enc" > "$A.files.tar.gz.enc.sha256"
expect_fail "a. files archive checksum mismatch" "$A" "checksum FAILED"

VICTIM=$(cd "$WORK/src_files" && find . -type f -size +0 | sed 's|^\./||' | sort | head -1)
docker run --rm --network none -v "$VOL:/d" alpine rm "/d/$VICTIM"
B=$(take_backup); expect_fail "b. blob missing from backed-up volume" "$B" "MISSING   $VICTIM"

VICTIM2=$(cd "$WORK/src_files" && find . -type f -size +16c | sed 's|^\./||' | sort | sed -n 2p)
docker run --rm --network none -v "$VOL:/d" alpine sh -c "printf X | dd of=/d/$VICTIM2 bs=1 seek=0 conv=notrunc 2>/dev/null"
C=$(take_backup); expect_fail "c. blob corrupted, same size" "$C" "CHECKSUM  $VICTIM2"

echo "full recovery drill PASSED (all drill containers, volumes, networks, keys and sets removed on exit)"

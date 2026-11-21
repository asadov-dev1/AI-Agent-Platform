#!/usr/bin/env bash
# Restore + migration drill against a DISPOSABLE PostgreSQL server.
#
#   scripts/restore_drill.sh <set-or-dump> [--live-revision REV] [--downgrade-cycle]
#
# Starts its own PostgreSQL container (same pgvector image as the stack) on its
# own --internal Docker network, data on tmpfs, no published port. It never
# talks to the stack's postgres service. Then:
#   1. restores the backup with scripts/restore.sh (sha256 + AES-GCM checked first)
#   2. compares FK / index counts with the dump's table of contents
#   3. --live-revision: upgrades the copy to REV first, to match the deployed DB
#   4. records exact per-table row counts, runs `alembic upgrade head` (timed),
#      checks the revision is the single head and no pre-existing table lost rows
#   5. --downgrade-cycle: downgrades back to the starting revision and re-upgrades,
#      re-checking row counts (NOTE: it is the drill copy that is downgraded)
# Everything it created is removed on exit, whatever the outcome.
#
# BACKUP_KEY_FILE is required for encrypted (.enc) sets. Exit 0 only if every check passed.
set -euo pipefail
cd "$(dirname "$0")/.."
SET="${1:?usage: restore_drill.sh <set-or-dump> [--live-revision REV] [--downgrade-cycle]}"; shift
LIVE_REV=""; CYCLE=0
while [ $# -gt 0 ]; do case "$1" in
  --live-revision) LIVE_REV="$2"; shift 2;; --downgrade-cycle) CYCLE=1; shift;;
  *) echo "unknown argument: $1" >&2; exit 2;; esac; done
PY="${DRILL_PYTHON:-$( [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3 )}"
IMAGE="${DRILL_PG_IMAGE:-ai-agent-platform-postgres:16-pgvector}"
ID="aiagent-restore-drill-$$"; DB=drill
WORK="$(mktemp -d)"; chmod 700 "$WORK"
pass() { echo "  PASS  $*"; }
fail() { echo "  FAIL  $*" >&2; exit 1; }
cleanup() { docker rm -f "$ID-pg" >/dev/null 2>&1 || true; docker network rm "$ID-net" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

echo "== disposable server $ID-pg ($IMAGE)"
PW=$("$PY" -c 'import secrets;print(secrets.token_hex(16))')
docker network create --internal --label purpose=restore-drill "$ID-net" >/dev/null
docker run -d --name "$ID-pg" --network "$ID-net" --label purpose=restore-drill \
  -e POSTGRES_USER=aiagent -e POSTGRES_PASSWORD="$PW" -e POSTGRES_DB=postgres \
  --tmpfs /var/lib/postgresql/data:rw,size=2g "$IMAGE" >/dev/null
for _ in $(seq 1 60); do docker exec "$ID-pg" pg_isready -U aiagent -d postgres -q 2>/dev/null && break; sleep 1; done
# pg_isready can succeed during the image's init-time restart; require a real query.
for _ in $(seq 1 30); do docker exec "$ID-pg" psql -U aiagent -d postgres -Atc 'select 1' >/dev/null 2>&1 && break; sleep 1; done
IP=$(docker inspect "$ID-pg" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
[ -n "$IP" ] || fail "no address for drill server"
[ -z "$(docker port "$ID-pg")" ] && pass "server up at $IP, no published port"
q() { docker exec "$ID-pg" psql -U aiagent -d "$DB" -At -v ON_ERROR_STOP=1 -c "$1"; }

echo "== restore"
DB_EXEC="docker exec -i $ID-pg" scripts/restore.sh database "$SET" "$DB" >/dev/null || fail "restore.sh database"
pass "restore.sh database completed"
# The same decrypt path restore.sh used, to read the TOC.
BASE="${SET%.manifest.json}"; BASE="${BASE%.sha256}"; BASE="${BASE%.enc}"; BASE="${BASE%.dump}"
if [ -f "$BASE.dump.enc" ]; then
  "$PY" -m app.maintenance.backup_crypt decrypt --key-file "$BACKUP_KEY_FILE" < "$BASE.dump.enc" | docker exec -i "$ID-pg" pg_restore --list > "$WORK/toc"
else
  docker exec -i "$ID-pg" pg_restore --list < "$BASE.dump" > "$WORK/toc"
fi
TOC_FK=$(grep -c ' FK CONSTRAINT ' "$WORK/toc" || true); TOC_IDX=$(grep -c ' INDEX ' "$WORK/toc" || true)
DB_FK=$(q "select count(*) from pg_constraint c join pg_namespace n on n.oid=c.connamespace where n.nspname='public' and contype='f'")
DB_IDX=$(q "select count(*) from pg_indexes i where schemaname='public' and not exists (select 1 from pg_constraint c where c.conname=i.indexname)")
[ "$TOC_FK" = "$DB_FK" ] && [ "$TOC_IDX" = "$DB_IDX" ] && pass "objects match dump TOC: $DB_FK FK, $DB_IDX indexes" \
  || fail "restored objects differ from TOC (FK $DB_FK/$TOC_FK, index $DB_IDX/$TOC_IDX): incomplete restore"
[ "$(q 'select count(*) from pg_index where not indisvalid')" = 0 ] && pass "no invalid indexes" || fail "invalid indexes"
[ "$(q 'select count(*) from pg_constraint where not convalidated')" = 0 ] && pass "all constraints validated" || fail "unvalidated constraints"
START=$(q "select version_num from alembic_version"); pass "restored revision $START"

export DATABASE_URL="postgresql+asyncpg://aiagent:$PW@$IP:5432/$DB"
export REDIS_URL="redis://127.0.0.1:1/0" CELERY_BROKER_URL="redis://127.0.0.1:1/1"   # never used by alembic
alembic() { "$PY" -m alembic "$@"; }
counts() { q "select string_agg(format('select %L t, count(*) c from public.%I', tablename, tablename), ' union all ' order by tablename) from pg_tables where schemaname='public'" > "$WORK/cq"
           docker exec -i "$ID-pg" psql -U aiagent -d "$DB" -At -F' ' -v ON_ERROR_STOP=1 < "$WORK/cq" | sort; }
lost_rows() {  # tables in $1 whose count dropped or that vanished in $2
  awk 'NR==FNR{a[$1]=$2;next} {b[$1]=$2} END{for(t in a) if(!(t in b) || b[t]<a[t]) print t, a[t]"->"(t in b?b[t]:"missing")}' "$1" "$2"; }

if [ -n "$LIVE_REV" ]; then
  alembic upgrade "$LIVE_REV" > "$WORK/live.log" 2>&1 || { tail -5 "$WORK/live.log"; fail "upgrade to live revision $LIVE_REV"; }
  START="$LIVE_REV"; pass "copy brought to live revision $LIVE_REV"
fi
HEAD=$(alembic heads 2>/dev/null | awk '{print $1}')
[ "$(echo "$HEAD" | wc -l)" = 1 ] || fail "expected one alembic head, got: $HEAD"
counts > "$WORK/c0"

echo "== upgrade $START -> $HEAD"
T0=$(date +%s.%N)
alembic upgrade head > "$WORK/up.log" 2>&1 || { tail -5 "$WORK/up.log"; fail "alembic upgrade head"; }
STEPS=$(grep -c 'Running upgrade' "$WORK/up.log" || true)
pass "upgrade: $STEPS step(s) in $(echo "$(date +%s.%N) - $T0" | bc) s"
[ "$(q 'select version_num from alembic_version')" = "$HEAD" ] && pass "revision is head $HEAD" || fail "revision not at head"
counts > "$WORK/c1"; L=$(lost_rows "$WORK/c0" "$WORK/c1")
[ -z "$L" ] && pass "no pre-existing table lost rows" || fail "rows lost by upgrade: $L"

if [ "$CYCLE" = 1 ]; then
  echo "== downgrade cycle $HEAD -> $START -> $HEAD (drill copy only)"
  alembic downgrade "$START" > "$WORK/down.log" 2>&1 || { tail -5 "$WORK/down.log"; fail "downgrade to $START"; }
  pass "downgrade: $(grep -c 'Running downgrade' "$WORK/down.log" || true) step(s)"
  counts > "$WORK/c2"; L=$(lost_rows "$WORK/c0" "$WORK/c2")
  [ -z "$L" ] && pass "pre-existing tables keep their rows after downgrade" || fail "rows lost by downgrade: $L"
  alembic upgrade head > "$WORK/up2.log" 2>&1 || fail "re-upgrade"
  pass "re-upgrade to $HEAD"
fi
echo "restore drill PASSED (all drill containers and networks removed on exit)"

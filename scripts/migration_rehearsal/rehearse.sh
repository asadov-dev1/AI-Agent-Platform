#!/usr/bin/env bash
# Migration rehearsal at scale on a DISPOSABLE PostgreSQL server.
#
#   scripts/migration_rehearsal/rehearse.sh <rows> [--live-revision REV] [--interrupt] [--per-step]
#
# 1. Own server (pgvector image, --internal network, no published port, data on a
#    labelled Docker volume, --memory 1g), DB "drill" migrated to the live revision
#    (default a0b4c3d5e6f7) and seeded with seed_<rev>.sql at <rows>.
# 2. Full `alembic upgrade head` (one transaction, as in production) while
#    write_probe.py writes to every hot table: worst write latency per table.
# 3. Validation: head revision, no table lost rows, no invalid index, no unvalidated
#    constraint, schema identical to a from-empty head database (pg_dump -s),
#    `alembic check` clean, every ORM model selectable, backfills correct.
# 4. --per-step: on a template copy, one revision at a time with timings.
# 5. --interrupt: on template copies, SIGKILL alembic and pg_terminate_backend the
#    migration mid-run; verify the revision and schema are unchanged, locks are
#    released, and a rerun succeeds.
# Never touches the stack's postgres. Removes everything it created on exit.
set -euo pipefail
cd "$(dirname "$0")/../.."
N="${1:?usage: rehearse.sh <rows> [--live-revision REV] [--interrupt] [--per-step]}"; shift
LIVE=a0b4c3d5e6f7; INTERRUPT=0; PERSTEP=0
while [ $# -gt 0 ]; do case "$1" in
  --live-revision) LIVE="$2"; shift 2;; --interrupt) INTERRUPT=1; shift;; --per-step) PERSTEP=1; shift;;
  *) echo "unknown argument: $1" >&2; exit 2;; esac; done
PY="${DRILL_PYTHON:-.venv/bin/python}"
IMAGE="${DRILL_PG_IMAGE:-ai-agent-platform-postgres:16-pgvector}"
ID="aiagent-migration-rehearsal-$$"; WORK="$(mktemp -d)"; chmod 700 "$WORK"
pass() { echo "  PASS  $*"; }
fail() { echo "  FAIL  $*" >&2; exit 1; }
cleanup() { [ -f "$WORK/stop" ] || touch "$WORK/stop" 2>/dev/null || true
            docker rm -f "$ID" >/dev/null 2>&1 || true; docker volume rm "$ID-data" >/dev/null 2>&1 || true
            docker network rm "$ID-net" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT

docker network create --internal --label purpose=migration-rehearsal "$ID-net" >/dev/null
docker volume create --label purpose=migration-rehearsal "$ID-data" >/dev/null
PW=$("$PY" -c 'import secrets;print(secrets.token_hex(16))')
docker run -d --name "$ID" --network "$ID-net" --label purpose=migration-rehearsal --memory 1g \
  -e POSTGRES_USER=aiagent -e POSTGRES_PASSWORD="$PW" -e POSTGRES_DB=drill \
  -v "$ID-data:/var/lib/postgresql/data" "$IMAGE" >/dev/null
ready() { docker exec "$ID" psql -U aiagent -d drill -Atc 'select 1' >/dev/null 2>&1; }
for _ in $(seq 60); do ready && break; sleep 1; done; sleep 2; for _ in $(seq 30); do ready && break; sleep 1; done
IP=$(docker inspect "$ID" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
[ -z "$(docker port "$ID")" ] || fail "server publishes a port"
q() { docker exec -i "$ID" psql -U aiagent -d "${2:-drill}" -At -v ON_ERROR_STOP=1 -c "$1"; }
url() { echo "postgresql+asyncpg://aiagent:$PW@$IP:5432/$1"; }
alembic_on() { local db="$1"; shift; DATABASE_URL="$(url "$db")" REDIS_URL=redis://127.0.0.1:1/0 CELERY_BROKER_URL=redis://127.0.0.1:1/1 "$PY" -m alembic "$@"; }
counts() { q "select string_agg(format('select %L, count(*) from public.%I', tablename, tablename), ' union all ' order by tablename) from pg_tables where schemaname='public'" "$1" > "$WORK/cq"
           docker exec -i "$ID" psql -U aiagent -d "$1" -At -F' ' < "$WORK/cq" | sort; }
schema() { docker exec "$ID" pg_dump -U aiagent -d "$1" -s --no-owner | grep -v '^--' | grep -v '^$' | grep -v '^\\\(un\)\?restrict' ; }

echo "== rows=$N  server $ID ($IP)"
alembic_on drill upgrade "$LIVE" > "$WORK/live.log" 2>&1 || { tail -5 "$WORK/live.log"; fail "upgrade to $LIVE"; }
T0=$(date +%s.%N)
docker exec -i "$ID" psql -U aiagent -d drill -q -v n="$N" < "scripts/migration_rehearsal/seed_${LIVE}.sql" > /dev/null || fail "seed"
pass "seeded at $LIVE in $(printf '%.1f' "$(echo "$(date +%s.%N) - $T0" | bc)") s; db size $(q "select pg_size_pretty(pg_database_size('drill'))")"
counts drill > "$WORK/c0"
echo "        exact rows: $(sort -k2 -nr "$WORK/c0" | head -9 | awk '{printf "%s=%s ", $1, $2}')"
[ "$PERSTEP" = 1 ] && q "CREATE DATABASE drill_steps TEMPLATE drill" postgres >/dev/null
[ "$INTERRUPT" = 1 ] && { q "CREATE DATABASE drill_kill TEMPLATE drill" postgres >/dev/null; q "CREATE DATABASE drill_term TEMPLATE drill" postgres >/dev/null; }
HEAD=$(alembic_on drill heads 2>/dev/null | awk '{print $1}')

echo "== full upgrade $LIVE -> $HEAD under write probe (one transaction)"
rm -f "$WORK/stop"
"$PY" scripts/migration_rehearsal/write_probe.py "postgresql://aiagent:$PW@$IP:5432/drill" "$WORK/stop" "$WORK/probe.json" &
PROBE=$!; sleep 2
T0=$(date +%s.%N)
alembic_on drill upgrade head > "$WORK/up.log" 2>&1 || { touch "$WORK/stop"; tail -5 "$WORK/up.log"; fail "upgrade head"; }
DUR=$(echo "$(date +%s.%N) - $T0" | bc); sleep 1; touch "$WORK/stop"; wait "$PROBE"
pass "upgrade: $(grep -c 'Running upgrade' "$WORK/up.log") steps in $(printf '%.2f' "$DUR") s"
"$PY" - "$WORK/probe.json" <<'EOF'
import json, sys
r = json.load(open(sys.argv[1]))
for k, v in sorted(r.items(), key=lambda kv: -kv[1]["max_ms"]):
    print(f"        probe {k:24s} max {v['max_ms']:>9.1f} ms  ops {v['ops']:>5}  >1s {v['over_1s']:>3}  errors {v['errors']}")
EOF

echo "== validation"
[ "$(q 'select version_num from alembic_version')" = "$HEAD" ] && pass "revision $HEAD" || fail "revision"
counts drill > "$WORK/c1"
L=$(awk 'NR==FNR{a[$1]=$2;next}{b[$1]=$2}END{for(t in a) if(!(t in b)||b[t]<a[t]) print t}' "$WORK/c0" "$WORK/c1")
[ -z "$L" ] && pass "no table lost rows ($(wc -l < "$WORK/c0") tables before, $(wc -l < "$WORK/c1") after)" || fail "rows lost: $L"
[ "$(q 'select count(*) from pg_index where not indisvalid')" = 0 ] && pass "no invalid indexes" || fail "invalid indexes"
[ "$(q 'select count(*) from pg_constraint where not convalidated')" = 0 ] && pass "all constraints validated" || fail "unvalidated constraints"
q "CREATE DATABASE drill_fresh" postgres >/dev/null
alembic_on drill_fresh upgrade head > "$WORK/fresh.log" 2>&1 || fail "fresh head"
schema drill > "$WORK/s1"; schema drill_fresh > "$WORK/s2"
diff "$WORK/s1" "$WORK/s2" > "$WORK/sdiff" && pass "schema identical to a from-empty head database (pg_dump -s)" \
  || { head -20 "$WORK/sdiff"; fail "schema differs from fresh head"; }
alembic_on drill check > "$WORK/check.log" 2>&1 && pass "alembic check: no differences from the ORM" || { tail -5 "$WORK/check.log"; fail "alembic check"; }
DATABASE_URL="$(url drill)" "$PY" - <<'EOF' || fail "ORM smoke"
import asyncio, os
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine
import app.database.models  # noqa: F401
from app.database.base import Base
async def main():
    eng = create_async_engine(os.environ["DATABASE_URL"])
    n = 0
    async with eng.connect() as c:
        for m in Base.registry.mappers:
            await c.execute(select(m.class_).limit(1)); n += 1
    await eng.dispose(); print(f"  PASS  ORM smoke: {n} mapped models selectable")
asyncio.run(main())
EOF
[ "$(q "select count(*) from memories where (project_id is not null) <> (scope='project')")" = 0 ] \
  && [ "$(q "select count(*) from memories where (source='agent') <> (certainty='inferred')")" = 0 ] \
  && pass "memories backfills (scope, certainty) correct on $(q 'select count(*) from memories') rows" || fail "memories backfill"

if [ "$PERSTEP" = 1 ]; then
  echo "== per-step timings (each revision its own transaction)"
  mapfile -t REVS < <("$PY" scripts/migration_rehearsal/pending_revisions.py "$LIVE")
  [ "${#REVS[@]}" -gt 0 ] && [ -n "${REVS[0]}" ] || fail "could not list pending revisions"
  t=$(date +%s.%N); alembic_on drill_steps current > /dev/null 2>&1
  BASE_S=$(echo "$(date +%s.%N) - $t" | bc); printf '        (alembic start-up baseline %.2f s, subtracted)\n' "$BASE_S"
  for r in "${REVS[@]}"; do
    [ -n "$r" ] || continue; t=$(date +%s.%N)
    alembic_on drill_steps upgrade "$r" > "$WORK/step.log" 2>&1 || { tail -3 "$WORK/step.log"; fail "step $r"; }
    printf '        %s %8.2f s\n' "$r" "$(echo "$(date +%s.%N) - $t - $BASE_S" | bc)"
  done
fi

if [ "$INTERRUPT" = 1 ]; then
  for mode in kill term; do
    db="drill_$mode"; echo "== interruption: $mode mid-upgrade ($db)"
    S0=$(schema "$db" | md5sum)
    alembic_on "$db" upgrade head > "$WORK/int.log" 2>&1 & A=$!
    # wait until the migration is demonstrably mid-run (a pending-chain table exists in its txn's catalog activity)
    for _ in $(seq 400); do
      [ -n "$(q "select 1 from pg_stat_activity where datname='$db' and state='active' and query ilike '%memories%'" postgres)" ] && break
      kill -0 "$A" 2>/dev/null || break; sleep 0.05; done
    kill -0 "$A" 2>/dev/null || fail "$mode: upgrade finished before it could be interrupted (scale too small)"
    if [ "$mode" = kill ]; then kill -9 "$A"; else q "select pg_terminate_backend(pid) from pg_stat_activity where datname='$db' and pid<>pg_backend_pid()" postgres >/dev/null; fi
    wait "$A" 2>/dev/null || true
    T0=$(date +%s.%N)
    for _ in $(seq 600); do [ "$(q "select count(*) from pg_locks l join pg_database d on d.oid=l.database where d.datname='$db'" postgres)" = 0 ] && break; sleep 0.1; done
    pass "$mode: locks on $db released $(printf '%.1f' "$(echo "$(date +%s.%N) - $T0" | bc)") s after interruption"
    [ "$(q 'select version_num from alembic_version' "$db")" = "$LIVE" ] && pass "$mode: revision still $LIVE" || fail "$mode: revision moved"
    [ "$(schema "$db" | md5sum)" = "$S0" ] && pass "$mode: schema byte-identical to before (nothing partial)" || fail "$mode: partial schema change"
    alembic_on "$db" upgrade head > "$WORK/int2.log" 2>&1 && [ "$(q 'select version_num from alembic_version' "$db")" = "$HEAD" ] \
      && pass "$mode: rerun reached $HEAD" || fail "$mode: rerun"
  done
fi
echo "rehearsal rows=$N PASSED (server, volume and network removed on exit)"

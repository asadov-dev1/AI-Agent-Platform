#!/usr/bin/env bash
# Application rollback + recovery drill on DISPOSABLE infrastructure.
#
#   scripts/rollback_drill/rollback_drill.sh [--old-image IMG] [--new-image IMG]
#
# OLD = the image deployed now (default ai-agent-platform-api:latest).
# NEW = the release candidate built from the working tree HEAD (default: built
#       as ai-agent-platform-api:drill-<short sha>; never tagged :latest).
# Own --internal network (10.213.77.0/24), PostgreSQL, Redis, file volume, throwaway
# secrets (ENVIRONMENT=production) and backup key. Nothing is published on the host.
#
#   1. OLD migrates an empty DB to its head, serves; seeded data + smoke (user A, file F1)
#   2. pre-release backup with the real backup.sh (encrypted)
#   3. NEW migrates to its head with the SAME env file (config/secret compatibility),
#      serves; smoke as A (existing data, F1, A's old token) + new user B (file F2)
#   4. ROLLBACK A, image only: OLD against the head-schema DB (no downgrade);
#      smoke as A and B, F1 + F2, B's token from NEW, new registration on OLD
#   5. ROLLBACK B, restore: pre-release set -> NEW database + NEW volume via restore.sh,
#      check-files, OLD against it; smoke as A with F1
# Prints a PASS/FAIL table; exit 0 only if every stage passed. Removes everything on exit.
set -uo pipefail
cd "$(dirname "$0")/../.."
OLD="ai-agent-platform-api:latest"; NEW=""
while [ $# -gt 0 ]; do case "$1" in
  --old-image) OLD="$2"; shift 2;; --new-image) NEW="$2"; shift 2;;
  *) echo "unknown argument: $1" >&2; exit 2;; esac; done
PY="${DRILL_PYTHON:-.venv/bin/python}"
PGIMG="${DRILL_PG_IMAGE:-ai-agent-platform-postgres:16-pgvector}"
ID="aiagent-rollback-drill-$$"; NET="$ID-net"; SUB=10.213.77
PG="$SUB.10"; RD="$SUB.11"; API="$SUB.20"
WORK="$(mktemp -d)"; chmod 700 "$WORK"
declare -a RESULTS=()
note() { RESULTS+=("$1|$2"); echo "  $1  $2"; }
die() { echo "  FAIL  $*" >&2; summary; exit 1; }
summary() { echo; echo "== summary"; for r in "${RESULTS[@]}"; do printf '  %-5s %s\n' "${r%%|*}" "${r#*|}"; done; }
cleanup() { docker rm -f "$ID-api" "$ID-pg" "$ID-redis" >/dev/null 2>&1
            docker volume rm "${ID}_file_data" "$ID-restored-files" >/dev/null 2>&1
            docker network rm "$NET" >/dev/null 2>&1; rm -rf "$WORK"; }
trap cleanup EXIT

if [ -z "$NEW" ]; then
  NEW="ai-agent-platform-api:drill-$(git rev-parse --short HEAD)"
  if ! docker image inspect "$NEW" >/dev/null 2>&1; then
    echo "== building release candidate $NEW from HEAD (target runtime)"
    [ -z "$(git status --porcelain -- app alembic.ini Dockerfile requirements*.txt pyproject.toml 2>/dev/null)" ] \
      || die "working tree has uncommitted application changes; commit first so the candidate equals HEAD"
    docker build -q --target runtime --label purpose=rollback-drill -t "$NEW" . > "$WORK/build.log" 2>&1 \
      || { tail -20 "$WORK/build.log"; die "candidate build"; }
  fi
fi
head_of() { docker run --rm --network none --entrypoint python "$1" -c 'from alembic.config import Config;from alembic.script import ScriptDirectory;print(ScriptDirectory.from_config(Config("alembic.ini")).get_current_head())'; }
OLD_HEAD=$(head_of "$OLD"); NEW_HEAD=$(head_of "$NEW")
echo "== OLD $OLD (head $OLD_HEAD)   NEW $NEW (head $NEW_HEAD)"

# ---- throwaway configuration shared by both versions -----------------------------------
rand() { "$PY" -c "import secrets;print(secrets.token_hex($1))"; }
PW=$(rand 16)
# docker --env-file keeps quotes literally (Compose strips them): unquote KEY='v' / KEY="v".
sed -E "s/^([A-Z0-9_]+)='(.*)'$/\1=\2/; s/^([A-Z0-9_]+)=\"(.*)\"$/\1=\2/" .env.example > "$WORK/env"; chmod 600 "$WORK/env"
setv() { "$PY" - "$WORK/env" "$1" "$2" <<'PYEOF'
import re, sys
path, key, value = sys.argv[1:4]
t = open(path).read(); line = f"{key}={value}"
t = re.sub(rf"^{key}=.*$", line, t, flags=re.M) if re.search(rf"^{key}=", t, re.M) else t + line + "\n"
open(path, "w").write(t)
PYEOF
}
setv ENVIRONMENT production; setv APP_SECRET_KEY "$(rand 32)"; setv TRUSTED_HOSTS "$API,localhost"
setv OPENROUTER_API_KEY rollback-drill-placeholder-not-a-real-key; setv CORS_ALLOWED_ORIGINS https://drill.invalid
setv METRICS_TOKEN "$(rand 24)"; setv FILE_STORAGE_BACKEND local
setv RATE_LIMIT_LOGIN_PER_MINUTE 1000; setv RATE_LIMIT_FILE_UPLOAD_PER_MINUTE 1000
dburl() { echo "postgresql+asyncpg://aiagent:$PW@$PG:5432/$1"; }

docker network create --internal --subnet "$SUB.0/24" --label purpose=rollback-drill "$NET" >/dev/null || die "network (subnet in use?)"
docker run -d --name "$ID-pg" --network "$NET" --ip "$PG" --label purpose=rollback-drill --memory 1g \
  -e POSTGRES_USER=aiagent -e POSTGRES_PASSWORD="$PW" -e POSTGRES_DB=drill \
  --tmpfs /var/lib/postgresql/data:rw,size=1g "$PGIMG" >/dev/null
REDIS_IMG="$(docker inspect ai-agent-platform-redis-1 --format '{{.Config.Image}}' 2>/dev/null || echo redis:7-alpine)"
docker image inspect "$REDIS_IMG" >/dev/null 2>&1 || die "redis image $REDIS_IMG not present locally (never pulled)"
docker run -d --name "$ID-redis" --network "$NET" --ip "$RD" --label purpose=rollback-drill "$REDIS_IMG" >/dev/null
for _ in $(seq 60); do docker exec "$ID-pg" psql -U aiagent -d drill -Atc 'select 1' >/dev/null 2>&1 && break; sleep 1; done
sleep 2; for _ in $(seq 30); do docker exec "$ID-pg" psql -U aiagent -d drill -Atc 'select 1' >/dev/null 2>&1 && break; sleep 1; done
docker volume create --label purpose=rollback-drill "${ID}_file_data" >/dev/null
docker run --rm -v "${ID}_file_data:/d" alpine chown 1000:1000 /d
q() { docker exec -i "$ID-pg" psql -U aiagent -d "${2:-drill}" -At -v ON_ERROR_STOP=1 -c "$1"; }

migrate() {  # <image> <db>
  docker run --rm --network "$NET" --env-file "$WORK/env" -e DATABASE_URL="$(dburl "$2")" \
    -e REDIS_URL="redis://$RD:6379/0" -e CELERY_BROKER_URL="redis://$RD:6379/1" \
    --entrypoint python "$1" -m alembic upgrade head > "$WORK/mig.log" 2>&1
}
start_api() {  # <image> <db> <volume>
  docker rm -f "$ID-api" >/dev/null 2>&1
  docker run -d --name "$ID-api" --network "$NET" --ip "$API" --label purpose=rollback-drill \
    --env-file "$WORK/env" -e DATABASE_URL="$(dburl "$2")" -e REDIS_URL="redis://$RD:6379/0" \
    -e CELERY_BROKER_URL="redis://$RD:6379/1" -e FILE_STORAGE_ROOT=/var/lib/ai-agent/files \
    -v "$3:/var/lib/ai-agent/files" --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
    "$1" python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 >/dev/null
  for _ in $(seq 60); do curl -s -o /dev/null --max-time 2 "http://$API:8000/health" && return 0; sleep 1; done
  docker logs "$ID-api" 2>&1 | tail -20; return 1
}
smoke() {  # <label> <args...>; output kept in $WORK/smoke.<label>
  local label="$1"; shift
  if "$PY" scripts/rollback_drill/api_smoke.py "http://$API:8000" "$@" > "$WORK/smoke.$label" 2>&1; then
    note PASS "$label ($(grep -c '  PASS' "$WORK/smoke.$label") checks)"
  else
    note FAIL "$label: $(grep '  FAIL' "$WORK/smoke.$label" | head -3 | tr '\n' ';')"
  fi
}
state() { grep "STATE $2=" "$WORK/smoke.$1" | head -1 | sed "s/.*STATE $2=//"; }

echo "== 1. OLD on a fresh DB"
migrate "$OLD" drill && [ "$(q 'select version_num from alembic_version')" = "$OLD_HEAD" ] \
  && note PASS "OLD image migrates empty DB to $OLD_HEAD" || die "OLD migrate: $(tail -3 "$WORK/mig.log")"
docker exec -i "$ID-pg" psql -U aiagent -d drill -q -v n=2000 < scripts/migration_rehearsal/seed_a0b4c3d5e6f7.sql >/dev/null 2>&1 \
  && note PASS "representative seed (n=2000) at $OLD_HEAD" || note SKIP "seed (only valid at a0b4c3d5e6f7)"
# The seed's project_files rows have synthetic keys and no blobs; keep only API-uploaded files.
q "delete from project_files where filename ~ '^f[0-9]+\.txt$'" >/dev/null
start_api "$OLD" drill "${ID}_file_data" && note PASS "OLD API serving" || die "OLD API start"
smoke old-userA drill_user_a; F1=$(state old-userA file); TA=$(state old-userA token)

echo "== 2. pre-release backup (real backup.sh, encrypted)"
"$PY" -m app.maintenance.backup_crypt genkey "$WORK/key" >/dev/null 2>&1; mkdir -m 700 "$WORK/bk"
docker stop "$ID-api" >/dev/null   # writers stopped, as in the runbook
DB_EXEC="docker exec -i $ID-pg" COMPOSE_PROJECT_NAME="$ID" BACKUP_KEY_FILE="$WORK/key" \
  scripts/backup.sh "$WORK/bk" > "$WORK/bk.log" 2>&1 && note PASS "backup.sh: $(tail -1 "$WORK/bk.log" | cut -c1-80)" || die "backup: $(tail -3 "$WORK/bk.log")"
SET=$(ls -1 "$WORK/bk"/aiagent_*.manifest.json | sed 's/\.manifest\.json$//')

echo "== 3. NEW: migrate + serve with the same configuration"
T0=$(date +%s.%N)
migrate "$NEW" drill && [ "$(q 'select version_num from alembic_version')" = "$NEW_HEAD" ] \
  && note PASS "NEW image migrates $OLD_HEAD -> $NEW_HEAD ($(printf '%.1f' "$(echo "$(date +%s.%N) - $T0" | bc)") s)" \
  || die "NEW migrate: $(tail -3 "$WORK/mig.log")"
start_api "$NEW" drill "${ID}_file_data" && note PASS "NEW API serving with OLD's env file (config/secret compatible)" || die "NEW API start"
smoke new-userA drill_user_a --existing "--check-file=$F1" "--check-token=$TA"
smoke new-userB drill_user_b; F2=$(state new-userB file); TB=$(state new-userB token)

echo "== 4. ROLLBACK A: OLD image against the head-schema DB (no downgrade)"
start_api "$OLD" drill "${ID}_file_data" && note PASS "OLD API starts against $NEW_HEAD schema" || note FAIL "OLD API start on head schema"
smoke rollbackA-userA drill_user_a --existing "--check-file=$F1"
smoke rollbackA-userB drill_user_b --existing "--check-file=$F2" "--check-token=$TB"
smoke rollbackA-userC drill_user_c
[ "$(q 'select version_num from alembic_version')" = "$NEW_HEAD" ] && note PASS "DB still at $NEW_HEAD after OLD ran (OLD does not migrate at start)" || note FAIL "revision changed"

echo "== 5. ROLLBACK B: restore pre-release backup, OLD against it"
docker stop "$ID-api" >/dev/null
DB_EXEC="docker exec -i $ID-pg" BACKUP_KEY_FILE="$WORK/key" scripts/restore.sh database "$SET" drill_restored > "$WORK/rs.log" 2>&1 \
  && note PASS "restore.sh database -> drill_restored" || die "restore db: $(tail -3 "$WORK/rs.log")"
BACKUP_KEY_FILE="$WORK/key" scripts/restore.sh files "$SET" "$WORK/restored_files" > "$WORK/rf.log" 2>&1 \
  && DB_EXEC="docker exec -i $ID-pg" scripts/restore.sh check-files drill_restored "$WORK/restored_files" > "$WORK/cf.log" 2>&1 \
  && note PASS "restore.sh files + $(tail -1 "$WORK/cf.log" | cut -c1-60)" \
  || { cat "$WORK/rf.log" "$WORK/cf.log" 2>&1 | tail -8; die "restore files / check-files"; }
docker volume create --label purpose=rollback-drill "$ID-restored-files" >/dev/null
docker run --rm --network none -v "$WORK/restored_files:/s:ro" -v "$ID-restored-files:/d" alpine sh -c 'cp -a /s/. /d/ && chown -R 1000:1000 /d'
[ "$(q 'select version_num from alembic_version' drill_restored)" = "$OLD_HEAD" ] && note PASS "restored DB at $OLD_HEAD" || note FAIL "restored revision"
start_api "$OLD" drill_restored "$ID-restored-files" && note PASS "OLD API serving the restored DB + files" || die "OLD on restored"
smoke rollbackB-userA drill_user_a --existing "--check-file=$F1"
B_ROWS=$(q "select count(*) from users where username='drill_user_b'" drill_restored)
[ "$B_ROWS" = 0 ] && note PASS "restored state excludes post-backup writes (user B absent: expected data loss window)" || note FAIL "user B present"

summary
! printf '%s\n' "${RESULTS[@]}" | grep -q '^FAIL'

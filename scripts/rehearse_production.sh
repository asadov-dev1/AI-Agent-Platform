#!/usr/bin/env bash
# Rehearses the production Compose overlay in a fully isolated Compose project
# (own containers, network, volumes and images; its own host port) -- the live
# stack is never touched. Uses throw-away secrets and a placeholder LLM key, so
# no provider call or spend can occur. Skips docker-socket-proxy and
# sandbox-worker (they need the host Docker socket / AppArmor profile; the
# sandbox path is covered by the C4 report, not by this rehearsal).
#
#   scripts/rehearse_production.sh up       build, start, migrate, verify
#   scripts/rehearse_production.sh down     remove ONLY this rehearsal project
#
# Needs: docker compose, curl, python3. Host port: REHEARSAL_PORT (default 18001,
# must be free -- the script refuses otherwise).
set -euo pipefail
cd "$(dirname "$0")/.."
PROJECT=aiagent-rehearsal
PORT="${REHEARSAL_PORT:-18001}"
STATE="${REHEARSAL_DIR:-/tmp/${PROJECT}-state}"
ENVF="$STATE/env"
DC=(docker compose -p "$PROJECT" --env-file "$ENVF" -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.minio.yml)
SERVICES=(postgres redis minio minio-init migrate api worker beat)
rand() { python3 -c "import secrets; print(secrets.token_hex($1))"; }
ok() { echo "  PASS  $*"; }
bad() { echo "  FAIL  $*" >&2; exit 1; }

if [ "${1:-up}" = "down" ]; then
  "${DC[@]}" down -v --remove-orphans
  rm -rf "$STATE"; exit 0
fi

if [ -z "$(docker ps -q --filter "label=com.docker.compose.project=$PROJECT")" ] \
   && ss -ltn | awk '{print $4}' | grep -qE "[:.]${PORT}\$"; then
  echo "host port $PORT is in use; set REHEARSAL_PORT to a free port" >&2; exit 1
fi
mkdir -p "$STATE"; chmod 700 "$STATE"
if [ ! -f "$ENVF" ]; then
  cp .env.example "$ENVF"; chmod 600 "$ENVF"
  set_var() { python3 - "$ENVF" "$1" "$2" <<'PY'
import re, sys
path, key, value = sys.argv[1:4]
text = open(path).read()
line = f"{key}={value}"
text = re.sub(rf"^{key}=.*$", line, text, flags=re.M) if re.search(rf"^{key}=", text, re.M) else text + line + "\n"
open(path, "w").write(text)
PY
  }
  set_var ENVIRONMENT production
  set_var API_HOST_PORT "$PORT"; set_var API_BIND 127.0.0.1
  set_var TRUSTED_HOSTS "127.0.0.1,localhost"
  set_var APP_SECRET_KEY "$(rand 32)"
  set_var POSTGRES_PASSWORD "$(rand 16)"; set_var POSTGRES_DB aiagent_rehearsal
  set_var OPENROUTER_API_KEY "rehearsal-placeholder-not-a-real-key"
  set_var CORS_ALLOWED_ORIGINS "https://rehearsal.invalid"
  set_var METRICS_TOKEN "$(rand 24)"
  set_var WORKER_REPLICAS 2
  set_var MINIO_ROOT_USER "rehearsal$(rand 3)"; set_var MINIO_ROOT_PASSWORD "$(rand 16)"
  set_var MINIO_IMAGE "${MINIO_IMAGE:-minio/minio:RELEASE.2025-09-07T16-13-09Z}"
  set_var S3_BUCKET rehearsal-files
fi

echo "== config check"; "${DC[@]}" config --quiet && ok "compose config renders"
"${DC[@]}" config | grep -q "published: \"$PORT\"" && ok "API published on host port $PORT" || bad "unexpected API port"
echo "== build + start (${SERVICES[*]})"
"${DC[@]}" up -d --build "${SERVICES[@]}"
for _ in $(seq 1 60); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/health" || true)" = 200 ] && break; sleep 2
done
echo "== verify"
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/health")" = 200 ] && ok "/health 200" || bad "/health"
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/docs")" = 404 ] && ok "/docs disabled in production" || bad "/docs exposed"
echo "rehearsal stack is up (project $PROJECT, port $PORT); state in $STATE"

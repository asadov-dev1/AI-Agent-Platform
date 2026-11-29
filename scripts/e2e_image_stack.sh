#!/usr/bin/env bash
# Disposable, IMAGE-BASED end-to-end stack: the application images are built
# from the current source and run in their own Compose project with their own
# PostgreSQL, Redis, volumes and networks. Nothing is shared with the live
# `ai-agent-platform` project or with scripts/e2e_stack.sh.
#
#   scripts/e2e_image_stack.sh up      build images, start, migrate, seed, verify
#   scripts/e2e_image_stack.sh logs    scan service logs for errors
#   scripts/e2e_image_stack.sh down    remove ONLY this project (containers,
#                                      volumes, networks, images it built)
#
# Then:  cd frontend && E2E_API_URL=http://127.0.0.1:$PORT PLAYWRIGHT_PROD=1 \
#          E2E_IMAGE_STACK_PROJECT=aiagent-e2eimg npx playwright test
#
# Throw-away secrets, placeholder provider keys, the deterministic LLM stub on
# an internal network: no provider call or spend can occur. Not started:
# docker-socket-proxy and sandbox-worker (they need the host Docker socket and
# AppArmor profile; the sandbox path is covered by the C4 report).
set -euo pipefail
cd "$(dirname "$0")/.."
PROJECT=aiagent-e2eimg
PORT="${E2E_IMAGE_API_PORT:-18110}"
STATE="${E2E_IMAGE_STATE_DIR:-${TMPDIR:-/tmp}/${PROJECT}-state}"
ENVF="$STATE/env"
export E2E_APP_IMAGE="${PROJECT}-api"
DC=(docker compose -p "$PROJECT" --env-file "$ENVF" -f docker-compose.yml -f deploy/e2e/docker-compose.e2e-images.yml)
SERVICES=(postgres redis llmstub migrate api worker beat)
rand() { python3 -c "import secrets; print(secrets.token_hex($1))"; }
ok() { echo "  PASS  $*"; }
bad() { echo "  FAIL  $*" >&2; exit 1; }

case "$PORT" in 8001|8110|3000|3100) echo "refusing: port $PORT belongs to another stack" >&2; exit 2;; esac

cmd="${1:-up}"
if [ "$cmd" = "down" ]; then
  [ -f "$ENVF" ] || { echo "no state in $STATE; nothing to remove"; exit 0; }
  "${DC[@]}" down -v --remove-orphans --rmi local
  # `--rmi local` skips images that carry a tag; remove the ones this project built.
  for s in migrate api worker beat; do docker image rm "${PROJECT}-$s" >/dev/null 2>&1 || true; done
  rm -rf "$STATE"
  left=$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" | wc -l)
  vols=$(docker volume ls -q --filter "label=com.docker.compose.project=$PROJECT" | wc -l)
  nets=$(docker network ls -q --filter "label=com.docker.compose.project=$PROJECT" | wc -l)
  echo "cleanup: containers=$left volumes=$vols networks=$nets"
  [ "$left$vols$nets" = "000" ] || bad "project $PROJECT left resources behind"
  exit 0
fi
if [ "$cmd" = "logs" ]; then
  # Errors worth a look; the counts are reported, never hidden.
  for s in "${SERVICES[@]}"; do
    n=$("${DC[@]}" logs --no-color "$s" 2>&1 | grep -ciE 'traceback|"level": ?"(error|critical)"| ERROR | CRITICAL ' || true)
    echo "  $s: $n error lines"
  done
  exit 0
fi
[ "$cmd" = "up" ] || { echo "usage: $0 up|logs|down" >&2; exit 2; }

if [ -z "$(docker ps -q --filter "label=com.docker.compose.project=$PROJECT")" ] \
   && ss -ltn | awk '{print $4}' | grep -qE "[:.]${PORT}\$"; then
  echo "host port $PORT is in use; set E2E_IMAGE_API_PORT to a free port" >&2; exit 1
fi
mkdir -p "$STATE"; chmod 700 "$STATE"
if [ ! -f "$ENVF" ]; then
  cp .env.example "$ENVF"; chmod 600 "$ENVF"
  set_var() { python3 - "$ENVF" "$1" "$2" <<'PY'
import re, sys
path, key, value = sys.argv[1:4]
text = open(path).read()
line = f"{key}={value}"
text = re.sub(rf"^{key}=.*$", lambda _m: line, text, flags=re.M) if re.search(rf"^{key}=", text, re.M) else text + line + "\n"
open(path, "w").write(text)
PY
  }
  set_var ENVIRONMENT development
  set_var API_HOST_PORT "$PORT"
  set_var APP_SECRET_KEY "$(rand 32)"
  set_var POSTGRES_USER aiagent_e2e
  set_var POSTGRES_PASSWORD "$(rand 16)"
  # The fixture scripts refuse any database not named aiagent_e2e.
  set_var POSTGRES_DB aiagent_e2e
  set_var OPENROUTER_API_KEY e2e-stub-not-a-real-key
  set_var OPENROUTER_BASE_URL http://llmstub:8119/v1/chat/completions
  set_var CORS_ALLOWED_ORIGINS "http://localhost:${PLAYWRIGHT_PORT:-3100}"
  # Same isolated-only ceiling as scripts/e2e_env.sh: the suite registers
  # many accounts from one IP. Production keeps 5/min.
  set_var RATE_LIMIT_LOGIN_PER_MINUTE 60
  set_var FILE_STORAGE_BACKEND local
  set_var ALERT_WEBHOOK_URL ""
fi

echo "== config check"
"${DC[@]}" config --quiet && ok "compose config renders"
"${DC[@]}" config --format json | python3 -c '
import json, sys
c = json.load(sys.stdin)
port = sys.argv[1]
pub = [(n, p) for n, s in c["services"].items() for p in s.get("ports", [])]
assert pub == [("api", pub[0][1])] and pub[0][1].get("host_ip") == "127.0.0.1" and str(pub[0][1]["published"]) == port, pub
for n in ("postgres", "redis", "worker", "beat", "llmstub", "migrate"):
    assert list(c["services"][n]["networks"]) == ["e2e_internal"], (n, c["services"][n]["networks"])
assert c["networks"]["e2e_internal"].get("internal") is True
' "$PORT" && ok "only the API is published (127.0.0.1:$PORT); data services and workers on an internal network"

echo "== build images from current source ($(git rev-parse --short HEAD)$(git diff --quiet HEAD -- app alembic.ini requirements*.txt Dockerfile || echo ', with uncommitted backend changes'))"
"${DC[@]}" build api migrate worker beat
echo "== start (${SERVICES[*]})"
"${DC[@]}" up -d "${SERVICES[@]}"
for _ in $(seq 1 90); do
  [ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/health" || true)" = 200 ] && break; sleep 2
done
echo "== verify"
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/health")" = 200 ] && ok "/health 200" || bad "/health"
mig=$("${DC[@]}" ps -a --format '{{.Service}} {{.State}} {{.ExitCode}}' migrate)
[ "$mig" = "migrate exited 0" ] && ok "migrations applied to the disposable aiagent_e2e ($mig)" || bad "migrate: $mig"
head_rev=$("${DC[@]}" exec -T postgres psql -U aiagent_e2e -d aiagent_e2e -Atc "select version_num from alembic_version")
ok "disposable DB at alembic revision $head_rev"
for s in api worker postgres redis llmstub; do
  for _ in $(seq 1 30); do
    h=$("${DC[@]}" ps --format '{{.Health}}' "$s"); [ "$h" = healthy ] && break; sleep 2
  done
  [ "$h" = healthy ] && ok "$s healthy" || bad "$s health: $h"
done
"${DC[@]}" exec -T worker python -c "import urllib.request; urllib.request.urlopen('https://openrouter.ai', timeout=5)" >/dev/null 2>&1 \
  && bad "worker can reach the internet" || ok "worker has no route to external providers"
echo "== seed marketplace listing (inside the API image)"
"${DC[@]}" exec -T -e E2E_API_URL=http://127.0.0.1:8000 api python - < scripts/e2e_seed_marketplace.py
echo "image E2E stack is up: project $PROJECT, API http://127.0.0.1:$PORT, state $STATE"

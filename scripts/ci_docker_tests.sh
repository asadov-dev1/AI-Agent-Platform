#!/usr/bin/env bash
# Run the Docker-dependent integration tests and FAIL on any unexpected skip.
#
# These tests skip themselves when a prerequisite is missing (Docker CLI, a
# local image, a built SDK, the docker-sandbox AppArmor profile). In the
# `backend` CI job they all skip silently. This job provides the prerequisites
# and turns every remaining skip into a failure unless it matches
# ALLOWED_SKIP_REGEX, so a skip is always a visible, deliberate decision.
#
# Isolation: a throwaway pgvector/pgvector:0.8.0-pg16 and redis:7-alpine on a
# private bridge network with NO published host ports; the CI placeholder env
# (never .env). Only containers started here are removed (by exact name); the
# tests themselves remove only the containers they create.
#
# Usage:
#   scripts/ci_docker_tests.sh
# Env:
#   PYTHON              interpreter with requirements-dev installed (default .venv/bin/python)
#   CI_PREPARE=1        build ai-agent-platform-postgres:16-pgvector, pull node:20-slim
#                       and alpine, and build sdks/typescript (CI does this; locally the
#                       default is to use what is already present and never pull)
#   ALLOWED_SKIP_REGEX  Python regex matched against "<test id>: <skip reason>"; matches are allowed
set -euo pipefail
cd "$(dirname "$0")/.."

PYTHON="${PYTHON:-.venv/bin/python}"
RUN_ID="cidocker-$$-$RANDOM"
NET="$RUN_ID-net"
REPORT="$(mktemp -d)/junit.xml"
FILES=(
  tests/integration/test_restore_script.py
  tests/integration/test_sandbox_node_runtime.py
  tests/integration/test_sandbox_orphan_reaper.py
  tests/integration/test_ts_sdk_e2e.py
  tests/unit/test_apparmor_deployment.py
)

cleanup() {
  docker rm -f "$RUN_ID-pg" "$RUN_ID-redis" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

step() { printf '\n=== %s\n' "$*"; }

for f in "${FILES[@]}"; do [ -f "$f" ] || { echo "missing test file: $f" >&2; exit 2; }; done

if [ "${CI_PREPARE:-0}" = "1" ]; then
  step "prepare prerequisites"
  docker build -t ai-agent-platform-postgres:16-pgvector deploy/postgres
  docker pull node:20-slim
  docker pull alpine
  (cd sdks/typescript && npm ci && npm run build)
fi

step "prerequisites present"
for img in ai-agent-platform-postgres:16-pgvector node:20-slim alpine pgvector/pgvector:0.8.0-pg16 redis:7-alpine; do
  if docker image inspect "$img" >/dev/null 2>&1; then echo "image ok: $img"; else echo "image MISSING: $img"; fi
done
[ -f sdks/typescript/dist/index.js ] && echo "ts sdk built" || echo "ts sdk NOT built"

step "throwaway database and redis ($RUN_ID, no published ports)"
docker network create "$NET" >/dev/null
docker run -d --name "$RUN_ID-pg" --network "$NET" \
  -e POSTGRES_USER=aiagent -e POSTGRES_PASSWORD=ci-password -e POSTGRES_DB=aiagent_test \
  pgvector/pgvector:0.8.0-pg16 >/dev/null
docker run -d --name "$RUN_ID-redis" --network "$NET" redis:7-alpine >/dev/null
for _ in $(seq 60); do
  docker exec "$RUN_ID-pg" pg_isready -U aiagent -d aiagent_test >/dev/null 2>&1 && break
  sleep 1
done
ip() { docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$1"; }
PG_IP="$(ip "$RUN_ID-pg")"; REDIS_IP="$(ip "$RUN_ID-redis")"

export ENVIRONMENT=development
export APP_SECRET_KEY=ci-only-secret-not-used-anywhere-else-0123456789
export JWT_ALGORITHM=HS256
export DATABASE_URL="postgresql+asyncpg://aiagent:ci-password@$PG_IP:5432/aiagent_test"
export REDIS_URL="redis://$REDIS_IP:6379/14"
export CELERY_BROKER_URL="redis://$REDIS_IP:6379/15"
export OPENROUTER_API_KEY=ci-placeholder-never-called
export CORS_ALLOWED_ORIGINS=http://localhost:3000
export FILE_STORAGE_ROOT="$(mktemp -d)"
unset DOCKER_HOST

step "migrate throwaway database"
"$PYTHON" -m alembic upgrade head >/dev/null

step "pytest (skips are reported with -rs)"
set +e
"$PYTHON" -m pytest "${FILES[@]}" -q -rs -p no:cacheprovider --junitxml="$REPORT"
rc=$?
set -e

step "skip audit"
set +e
"$PYTHON" - "$REPORT" "${ALLOWED_SKIP_REGEX:-}" <<'PY'
import re, sys, xml.etree.ElementTree as ET
report, allowed = sys.argv[1], sys.argv[2]
bad, ok = [], []
for case in ET.parse(report).iter("testcase"):
    s = case.find("skipped")
    if s is None:
        continue
    tid = f"{case.get('classname')}::{case.get('name')}"
    reason = s.get("message", "")
    line = f"{tid}: {reason}"
    (ok if allowed and re.search(allowed, line) else bad).append(line)
for line in ok:
    print("allowed skip:", line)
for line in bad:
    print("UNEXPECTED SKIP:", line)
print(f"{len(ok)} allowed skip(s), {len(bad)} unexpected skip(s)")
sys.exit(1 if bad else 0)
PY
audit=$?
set -e
exit $(( rc != 0 ? rc : audit ))

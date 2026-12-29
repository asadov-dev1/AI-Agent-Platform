#!/usr/bin/env bash
# Reproduce the `backend` job of .github/workflows/ci.yml locally on Python 3.12.
#
# Isolation: a private Docker network, a throwaway pgvector/pgvector:0.8.0-pg16
# (the CI service image) and redis:7-alpine, no published host ports, the CI
# job's own placeholder env (never .env). The repo is mounted read-only into
# the Dockerfile `test` target. Everything this script starts is removed on exit.
#
# Usage: scripts/ci_local_backend.sh [base-commit-for-migration-gate]
#
# PYTEST_WORKERS=N (optional, 1-5) runs the test step with pytest-xdist, one
# database (aiagent_test_gwK) and Redis index pair per worker; see
# tests/worker_isolation.py. Unset: serial, exactly as ci.yml runs it.
set -euo pipefail
cd "$(dirname "$0")/.."

IMAGE="${CI_TEST_IMAGE:-ai-agent-platform-test:py312-gate}"
RUN_ID="cilocal-$$-$RANDOM"
NET="$RUN_ID-net"
BASE="${1:-$(git rev-parse HEAD~1)}"

cleanup() {
  docker rm -f "$RUN_ID-pg" "$RUN_ID-redis" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

step() { printf '\n=== %s\n' "$*"; }

step "image: $IMAGE ($(docker run --rm "$IMAGE" python --version))"
docker network create --internal "$NET" >/dev/null
docker run -d --name "$RUN_ID-pg" --network "$NET" \
  -e POSTGRES_USER=aiagent -e POSTGRES_PASSWORD=ci-password -e POSTGRES_DB=aiagent_test \
  pgvector/pgvector:0.8.0-pg16 >/dev/null
docker run -d --name "$RUN_ID-redis" --network "$NET" redis:7-alpine >/dev/null
for _ in $(seq 60); do
  docker exec "$RUN_ID-pg" pg_isready -U aiagent -d aiagent_test >/dev/null 2>&1 && break
  sleep 1
done

in_ci() {
  docker run --rm --network "$NET" -v "$PWD:/app:ro" -w /app \
    -e PYTHONPATH=/app -e PYTHONDONTWRITEBYTECODE=1 \
    -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/app \
    -e ENVIRONMENT=development \
    -e APP_SECRET_KEY=ci-only-secret-not-used-anywhere-else-0123456789 \
    -e JWT_ALGORITHM=HS256 \
    -e DATABASE_URL="postgresql+asyncpg://aiagent:ci-password@$RUN_ID-pg:5432/aiagent_test" \
    -e REDIS_URL="redis://$RUN_ID-redis:6379/14" \
    -e CELERY_BROKER_URL="redis://$RUN_ID-redis:6379/15" \
    -e OPENROUTER_API_KEY=ci-placeholder-never-called \
    -e CORS_ALLOWED_ORIGINS=http://localhost:3000 \
    -e FILE_STORAGE_ROOT=/tmp/ci-files \
    "$IMAGE" "$@"
}

step "lint: ruff E9,F63,F7 (host ruff $(ruff --version))"
ruff check --isolated --select E9,F63,F7 app tests scripts

step "class-body annotations do not shadow Python 3.12 builtins"
in_ci python scripts/check_class_shadowing.py

step "workflow files are consistent with the repository"
in_ci python scripts/ci_verify_workflows.py

step "shell scripts parse"
for f in scripts/*.sh deploy/*.sh; do bash -n "$f"; done

step "migration safety gate since $BASE"
in_ci python scripts/migration_gate.py --since "$BASE" \
  || { echo "(gate needs git inside the image; re-running on host python)"; python3 scripts/migration_gate.py --since "$BASE"; }

step "migrations: upgrade, check, downgrade base, upgrade, check"
in_ci sh -c 'alembic upgrade head && alembic check && alembic downgrade base && alembic upgrade head && alembic check'

step "tests${PYTEST_WORKERS:+ (pytest-xdist, $PYTEST_WORKERS workers)}"
in_ci python -m pytest tests migration_tests -q -p no:cacheprovider -rs ${PYTEST_WORKERS:+-n "$PYTEST_WORKERS"}

step "Python SDK, CLI and MCP tests"
in_ci env PYTHONPATH=/app/sdks/python python -m pytest sdks/python/tests -q -p no:cacheprovider

step "backend CI job reproduced: all steps exited 0"

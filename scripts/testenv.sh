#!/usr/bin/env bash
# Source this file to point the test suite at the ISOLATED test database
# (aiagent_test) and separate Redis indexes (14/15) of the running
# Compose stack. Never run pytest against the raw .env: the suite
# TRUNCATEs tables and FLUSHDBs Redis.
#
#   . scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q
#
# Parallel (pytest-xdist, at most 5 workers; 4 measured as the safe default
# on the development host): each worker gets its own aiagent_test_gwK
# database and Redis index pair, see tests/worker_isolation.py.
#
#   . scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q -n 4
_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
_PGIP=$(docker inspect ai-agent-platform-postgres-1 --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
_RDIP=$(docker inspect ai-agent-platform-redis-1 --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
_PGUSER=$(grep '^POSTGRES_USER=' "$_ROOT/.env" | cut -d= -f2-)
_PW=$(grep '^POSTGRES_PASSWORD=' "$_ROOT/.env" | cut -d= -f2-)
_PWQ=$(python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1],safe=""))' "$_PW")
export ENVIRONMENT=development
export DATABASE_URL="postgresql+asyncpg://${_PGUSER}:${_PWQ}@${_PGIP}:5432/aiagent_test"
export REDIS_URL="redis://${_RDIP}:6379/14"
export CELERY_BROKER_URL="redis://${_RDIP}:6379/15"
unset _ROOT _PGIP _RDIP _PGUSER _PW _PWQ

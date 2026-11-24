#!/usr/bin/env bash
# Source this file to point an API / Celery process at the ISOLATED
# end-to-end environment of the running Compose stack:
#
#   database   aiagent_e2e       (never the live `aiagent`, never the
#                                 pytest-owned `aiagent_test`)
#   redis      index 12          (cache)   -- live uses 0/1, pytest 14/15
#   broker     index 13          (Celery)
#   files      <repo>/.e2e/files (dedicated FILE_STORAGE_ROOT, gitignored)
#   API        http://127.0.0.1:${E2E_API_PORT:-8110}
#   frontend   http://localhost:${PLAYWRIGHT_PORT:-3100}  (CORS origin)
#
# Used by scripts/e2e_stack.sh; see docs in that file.
_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ "${E2E_EXTERNAL_SERVICES:-0}" == "1" ]]; then
  # Hosted CI (or any caller with its own throwaway Postgres/Redis): the
  # caller supplies DATABASE_URL, REDIS_URL and CELERY_BROKER_URL. The
  # database must be named aiagent_e2e (checked below and in e2e_stack.sh).
  : "${DATABASE_URL:?E2E_EXTERNAL_SERVICES=1 needs DATABASE_URL}" "${REDIS_URL:?needs REDIS_URL}" "${CELERY_BROKER_URL:?needs CELERY_BROKER_URL}"
  case "${DATABASE_URL##*/}" in aiagent_e2e) ;; *) echo "refusing: DATABASE_URL must end in /aiagent_e2e" >&2; return 2 2>/dev/null || exit 2;; esac
  export E2E_DB_NAME="aiagent_e2e"
else
  _PGIP=$(docker inspect ai-agent-platform-postgres-1 --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
  _RDIP=$(docker inspect ai-agent-platform-redis-1 --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
  _PGUSER=$(grep '^POSTGRES_USER=' "$_ROOT/.env" | cut -d= -f2-)
  _PW=$(grep '^POSTGRES_PASSWORD=' "$_ROOT/.env" | cut -d= -f2-)
  _PWQ=$(python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1],safe=""))' "$_PW")
  export E2E_DB_NAME="aiagent_e2e"
  export DATABASE_URL="postgresql+asyncpg://${_PGUSER}:${_PWQ}@${_PGIP}:5432/${E2E_DB_NAME}"
  export REDIS_URL="redis://${_RDIP}:6379/12"
  export CELERY_BROKER_URL="redis://${_RDIP}:6379/13"
fi
export FILE_STORAGE_BACKEND="local"
export FILE_STORAGE_ROOT="$_ROOT/.e2e/files"
export E2E_API_PORT="${E2E_API_PORT:-8110}"
export PLAYWRIGHT_PORT="${PLAYWRIGHT_PORT:-3100}"
export CORS_ALLOWED_ORIGINS="http://localhost:${PLAYWRIGHT_PORT}"
# Registration shares the login limit (5/min per IP in production). The
# suite registers ~15 accounts from one IP, so the ISOLATED API only gets a
# higher ceiling; the live/production value is untouched.
export RATE_LIMIT_LOGIN_PER_MINUTE=60
export E2E_API_URL="http://127.0.0.1:${E2E_API_PORT}"
# LLM provider: a deterministic loopback stub (scripts/e2e_llm_stub.py) by
# default, so no prompt and no real API key leaves the host and the run
# needs no secrets (hosted CI). E2E_REAL_LLM=1 keeps the provider and key
# from .env for an explicit, paid provider check.
export E2E_LLM_STUB_PORT="${E2E_LLM_STUB_PORT:-8119}"
if [[ "${E2E_REAL_LLM:-0}" != "1" ]]; then
  export OPENROUTER_BASE_URL="http://127.0.0.1:${E2E_LLM_STUB_PORT}/v1/chat/completions"
  export EMBEDDING_BASE_URL="http://127.0.0.1:${E2E_LLM_STUB_PORT}/v1/embeddings"
  export OPENROUTER_API_KEY="e2e-stub-not-a-real-key"
  export EMBEDDING_API_KEY="e2e-stub-not-a-real-key"
fi
unset _ROOT _PGIP _RDIP _PGUSER _PW _PWQ 2>/dev/null || true

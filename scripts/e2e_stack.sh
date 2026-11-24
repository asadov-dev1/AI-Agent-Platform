#!/usr/bin/env bash
# Isolated end-to-end stack for the Playwright suite.
#
#   scripts/e2e_stack.sh up      create/migrate aiagent_e2e, start API + Celery
#   scripts/e2e_stack.sh down    stop the processes this script started
#   scripts/e2e_stack.sh seed    publish one approved marketplace listing
#   scripts/e2e_stack.sh status
#
# Runs the API and a Celery worker/beat from the host venv against the
# running Compose postgres/redis, using ONLY the isolated resources listed
# in scripts/e2e_env.sh (database aiagent_e2e, Redis 12/13, .e2e/files).
# It never touches the live `aiagent` database, the live containers, or
# the pytest database `aiagent_test`. Processes are tracked by pid files
# under .e2e/run; `down` signals only those pids.
#
# Then run the browser suite with the URL printed by `up`:
#   cd frontend && E2E_API_URL=http://127.0.0.1:8110 npx playwright test
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN="$ROOT/.e2e/run"
cd "$ROOT"
PY="${PYTHON:-.venv/bin/python}"   # CI sets PYTHON=python (no .venv on hosted runners)
# shellcheck source=/dev/null
. "$ROOT/scripts/e2e_env.sh"

case "$E2E_DB_NAME" in aiagent_e2e) ;; *) echo "refusing: unexpected DB $E2E_DB_NAME" >&2; exit 2;; esac

_alive() { [[ -f "$RUN/$1.pid" ]] && kill -0 "$(cat "$RUN/$1.pid")" 2>/dev/null; }

up() {
  mkdir -p "$RUN" "$FILE_STORAGE_ROOT"
  chmod 700 "$ROOT/.e2e" "$FILE_STORAGE_ROOT"
  if ss -ltn "( sport = :$E2E_API_PORT )" | grep -q LISTEN && ! _alive api; then
    echo "port $E2E_API_PORT is in use by another process; set E2E_API_PORT" >&2; exit 1
  fi
  if [[ "${E2E_EXTERNAL_SERVICES:-0}" != "1" ]]; then
    docker exec ai-agent-platform-postgres-1 sh -c \
      "psql -U \"\$POSTGRES_USER\" -d postgres -Atc \"select 1 from pg_database where datname='$E2E_DB_NAME'\" | grep -q 1 \
       || createdb -U \"\$POSTGRES_USER\" $E2E_DB_NAME"
  fi
  "$PY" -m alembic upgrade head
  if [[ "${E2E_REAL_LLM:-0}" != "1" ]]; then
    if ss -ltn "( sport = :$E2E_LLM_STUB_PORT )" | grep -q LISTEN && ! _alive llmstub; then
      echo "port $E2E_LLM_STUB_PORT is in use by another process; set E2E_LLM_STUB_PORT" >&2; exit 1
    fi
    _alive llmstub || { E2E_LLM_STUB_TOOL_DELAY="${E2E_LLM_STUB_TOOL_DELAY:-15}" nohup "$PY" scripts/e2e_llm_stub.py --port "$E2E_LLM_STUB_PORT" \
        >"$RUN/llmstub.log" 2>&1 & echo $! >"$RUN/llmstub.pid"; }
    for _ in $(seq 20); do curl -fsS "http://127.0.0.1:$E2E_LLM_STUB_PORT/health" >/dev/null 2>&1 && break; sleep 0.5; done
    curl -fsS "http://127.0.0.1:$E2E_LLM_STUB_PORT/health" >/dev/null || { echo "LLM stub did not start; see $RUN/llmstub.log" >&2; exit 1; }
  fi
  _alive api || { nohup "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$E2E_API_PORT" \
      >"$RUN/api.log" 2>&1 & echo $! >"$RUN/api.pid"; }
  _alive worker || { nohup "$PY" -m celery -A app.workers.celery_app.celery_app worker \
      --loglevel=info -Q chat -n "e2e-worker@%h" >"$RUN/worker.log" 2>&1 & echo $! >"$RUN/worker.pid"; }
  _alive beat || { nohup "$PY" -m celery -A app.workers.celery_app.celery_app beat \
      --loglevel=info --schedule="$RUN/celerybeat-schedule" >"$RUN/beat.log" 2>&1 & echo $! >"$RUN/beat.pid"; }
  for _ in $(seq 60); do
    curl -fsS "$E2E_API_URL/health" >/dev/null 2>&1 && { echo "E2E API ready: $E2E_API_URL"; return 0; }
    sleep 1
  done
  echo "E2E API did not become healthy; see $RUN/api.log" >&2; exit 1
}

down() {
  for p in beat worker api llmstub; do
    if _alive "$p"; then kill "$(cat "$RUN/$p.pid")"; echo "stopped $p"; fi
    rm -f "$RUN/$p.pid"
  done
}

seed() { "$PY" scripts/e2e_seed_marketplace.py; }

status() { for p in api worker beat llmstub; do _alive "$p" && echo "$p running" || echo "$p stopped"; done; }

"${1:-status}"

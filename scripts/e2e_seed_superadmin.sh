#!/usr/bin/env bash
# Runs scripts/e2e_seed_superadmin.py against the isolated E2E database:
#  * E2E_IMAGE_STACK_PROJECT=aiagent-e2eimg -> inside that disposable stack's
#    API container (scripts/e2e_image_stack.sh);
#  * otherwise -> the host venv with scripts/e2e_env.sh (scripts/e2e_stack.sh).
#   scripts/e2e_seed_superadmin.sh --username pw_sa_...
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [[ -n "${E2E_IMAGE_STACK_PROJECT:-}" ]]; then
  [[ "$E2E_IMAGE_STACK_PROJECT" == "aiagent-e2eimg" ]] || { echo "refusing: unknown project" >&2; exit 2; }
  STATE="${E2E_IMAGE_STATE_DIR:-${TMPDIR:-/tmp}/aiagent-e2eimg-state}"
  E2E_APP_IMAGE=aiagent-e2eimg-api API_HOST_PORT="${E2E_IMAGE_API_PORT:-18110}" \
  exec docker compose -p aiagent-e2eimg --env-file "$STATE/env" -f docker-compose.yml \
    -f deploy/e2e/docker-compose.e2e-images.yml exec -T api python - "$@" < scripts/e2e_seed_superadmin.py
fi
# shellcheck source=/dev/null
. "$ROOT/scripts/e2e_env.sh"
PYTHONPATH="$ROOT" exec "${PYTHON:-.venv/bin/python}" scripts/e2e_seed_superadmin.py "$@"

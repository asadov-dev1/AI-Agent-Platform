#!/usr/bin/env bash
# Health-gated rollout with automatic rollback for the Docker Compose deployment.
#
#   scripts/deploy.sh --env-file .env.production [--environment production|staging]
#                     [--compose "-f docker-compose.yml -f docker-compose.prod.yml [-f docker-compose.scale.yml]"]
#                     [--backup] [--health-timeout 120] [--dry-run]
#
# Sequence (stops at the first failure; nothing later runs):
#   1. preflight      validate_env.py + `docker compose config` (blocks on unsafe config)
#   2. snapshot       tag the images that are running NOW as rollback targets
#   3. backup         (optional --backup) encrypted, verified pre-deploy backup
#   4. build          build the new images; nothing is running them yet
#   5. migrate        alembic upgrade head. Transactional with a lock timeout, so a
#                     blocked migration fails cleanly and the OLD code keeps serving.
#   6. rollout        one service at a time: API first (must pass /ready), then workers
#                     (must become healthy), then beat, sandbox-worker. Each waits for
#                     health before the next starts.
#   7. verify         final /ready + alembic is at head
# On ANY failure after step 2 the services touched so far are rolled back to the
# snapshotted images and the script exits 1. The database is NOT downgraded:
# migrations follow expand/contract, so the previous release must work against the
# new schema (docs/OPERATIONS.md "Release & rollback"). --dry-run prints the plan
# and runs only the read-only preflight.
set -euo pipefail
cd "$(dirname "$0")/.."

ENV_FILE=".env"; ENVIRONMENT="production"; COMPOSE_ARGS="-f docker-compose.yml -f docker-compose.prod.yml"
BACKUP=0; TIMEOUT=120; DRY=0
while [ $# -gt 0 ]; do case "$1" in
  --env-file) ENV_FILE="$2"; shift 2;; --environment) ENVIRONMENT="$2"; shift 2;;
  --compose) COMPOSE_ARGS="$2"; shift 2;; --backup) BACKUP=1; shift;;
  --health-timeout) TIMEOUT="$2"; shift 2;; --dry-run) DRY=1; shift;;
  *) echo "unknown argument: $1" >&2; exit 2;; esac; done

PY="${DEPLOY_PYTHON:-$( [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3 )}"
STATE="${DEPLOY_STATE_DIR:-./.deploy}"; TS=$(date -u +%Y%m%dT%H%M%SZ)
DC=(docker compose --env-file "$ENV_FILE" $COMPOSE_ARGS)
# docker-socket-proxy is started before sandbox-worker because the rollout
# uses --no-deps, so Compose will not bring the proxy up on demand.
ROLLOUT_ORDER=(api worker worker-jobs worker-control worker-billing beat docker-socket-proxy sandbox-worker)
DONE=()
say() { echo "[deploy $(date -u +%H:%M:%S)] $*"; }
run() { say "+ $*"; [ "$DRY" = 1 ] || "$@"; }

running_services() { "${DC[@]}" ps --services --filter status=running 2>/dev/null || true; }
image_of() { local id; id=$("${DC[@]}" ps -q "$1" 2>/dev/null | head -1); [ -n "$id" ] && docker inspect --format '{{.Image}}' "$id"; }

container_ok() {  # healthy, or running when the image defines no healthcheck
  local cid="$1" health state
  health=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$cid")
  state=$(docker inspect --format '{{.State.Status}}' "$cid")
  [ "$health" = "healthy" ] || { [ -z "$health" ] && [ "$state" = "running" ]; }
}

wait_ready() {  # $1 = service
  local svc="$1" deadline=$(( $(date +%s) + TIMEOUT )) cid
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if [ "$svc" = api ]; then
      "${DC[@]}" exec -T api python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/ready',timeout=3).status==200 else 1)" >/dev/null 2>&1 && return 0
    else
      cid=$("${DC[@]}" ps -q "$svc" | head -1)
      [ -n "$cid" ] && container_ok "$cid" && return 0
    fi
    sleep 3
  done
  return 1
}

rollback() {
  say "ROLLING BACK services touched so far: ${DONE[*]:-none}"
  [ ${#DONE[@]} -gt 0 ] || return 0
  local override="$STATE/rollback-$TS.yml"
  { echo "services:"; for s in "${DONE[@]}"; do [ -f "$STATE/prev-$TS-$s" ] && echo "  $s: { image: $(cat "$STATE/prev-$TS-$s") }"; done; } > "$override"
  for s in "${DONE[@]}"; do
    docker compose --env-file "$ENV_FILE" $COMPOSE_ARGS -f "$override" up -d --no-deps --no-build --force-recreate "$s" || say "WARNING: rollback of $s failed -- manual action required"
  done
  say "rollback finished; verify with: ${DC[*]} ps"
}

say "release ${RELEASE_VERSION:-unversioned} -> environment=$ENVIRONMENT env-file=$ENV_FILE dry-run=$DRY"
# 1. preflight (read-only, always runs)
"$PY" scripts/validate_env.py --env-file "$ENV_FILE" --environment "$ENVIRONMENT"
"${DC[@]}" config -q
[ "$DRY" = 1 ] || mkdir -p "$STATE"

# 2. snapshot rollback targets
if [ "$DRY" = 0 ]; then
  for svc in $(running_services); do
    img=$(image_of "$svc" || true); [ -n "$img" ] || continue
    tag="aiagent-rollback/$svc:$TS"; docker tag "$img" "$tag"; echo "$tag" > "$STATE/prev-$TS-$svc"
    say "rollback target $svc -> $tag"
  done
else say "(dry-run) would tag running images as aiagent-rollback/<service>:$TS"; fi

# 3. optional backup (verified or the deploy stops)
[ "$BACKUP" = 0 ] || run scripts/backup.sh "${BACKUP_DIR:-./backups}"

# 4-5. build, migrate (old code keeps serving if either fails -- nothing was restarted)
run "${DC[@]}" build
run "${DC[@]}" run --rm migrate

# 6. rollout
trap 'rc=$?; if [ $rc -ne 0 ] && [ "$DRY" = 0 ]; then rollback; fi' EXIT
SERVICES="$("${DC[@]}" config --services)"
for svc in "${ROLLOUT_ORDER[@]}"; do
  if [ "$DRY" = 1 ]; then say "(dry-run) would roll $svc and wait until healthy"; continue; fi
  # Capture once: piping into `grep -q` can SIGPIPE docker compose under
  # `set -o pipefail`, making an existing service look absent.
  grep -qx "$svc" <<< "$SERVICES" || continue
  [ -f "$STATE/prev-$TS-$svc" ] || { say "$svc not running before; starting without rollback target"; }
  DONE+=("$svc")
  say "rolling $svc"
  "${DC[@]}" up -d --no-deps --no-build "$svc"
  wait_ready "$svc" || { say "FAILED: $svc did not become healthy within ${TIMEOUT}s"; exit 1; }
  say "$svc healthy"
done

# 7. verify
if [ "$DRY" = 0 ]; then
  wait_ready api || { say "FAILED: final readiness check"; exit 1; }
  HEAD=$("$PY" -m alembic heads 2>/dev/null | awk '{print $1}' | head -1 || true)
  CUR=$("${DC[@]}" run --rm --no-deps migrate python -m alembic current 2>/dev/null | awk '{print $1}' | tail -1 || true)
  [ -z "$HEAD" ] || [ "$HEAD" = "$CUR" ] || { say "FAILED: database revision '$CUR' is not head '$HEAD'"; exit 1; }
fi
trap - EXIT
say "deploy OK (release ${RELEASE_VERSION:-unversioned})"

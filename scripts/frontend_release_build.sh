#!/usr/bin/env bash
# Reproducible frontend release build from a committed revision.
#
#   scripts/frontend_release_build.sh <commit> <https-api-origin> [out-dir]
#
# - Builds from a clean `git worktree` of <commit>: no uncommitted edits, no
#   frontend/.env.local (which points at the live dev API) and no stale .next.
# - NEXT_PUBLIC_API_URL is the only build-time variable the bundle reads. It is
#   inlined into public JavaScript, so it must be a public origin, never a secret.
#   The source falls back to http://localhost:8001 when it is unset; this script
#   refuses to build without it and then verifies the fallback is absent.
# - `npm ci` from package-lock.json; lint, unit tests and the build all run.
# - Writes <out-dir>/release.json (commit, build id, API origin, tool versions,
#   lockfile hash). Nothing is deployed or published.
set -euo pipefail
cd "$(dirname "$0")/.."

COMMIT="${1:?usage: $0 <commit> <https-api-origin> [out-dir]}"
API="${2:?usage: $0 <commit> <https-api-origin> [out-dir]}"
OUT="${3:-$PWD/.release/frontend-$(git rev-parse --short "$COMMIT")}"
OUT="$(realpath -m -- "$OUT")"  # absolute: the build cd's into a temporary worktree
ALLOW_LOOPBACK="${ALLOW_LOOPBACK_API:-0}"   # 1 only for isolated validation builds

API="${API%/}"
if ! [[ "$API" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]]; then
  if [ "$ALLOW_LOOPBACK" = "1" ] && [[ "$API" =~ ^http://127\.0\.0\.1:[0-9]+$ ]]; then
    echo "WARNING: loopback API origin (validation build only, not releasable)"
  else
    echo "API origin must be https://host[:port] with no path (got: $API)" >&2; exit 2
  fi
fi
case "$API" in *localhost:8001*|*:8001) echo "refusing the live dev API port 8001" >&2; exit 2;; esac

SHA="$(git rev-parse --verify "$COMMIT^{commit}")"
WT="$(mktemp -d)/frontend-src"
cleanup() { git worktree remove --force "$WT" >/dev/null 2>&1 || true; }
trap cleanup EXIT INT TERM
git worktree add --detach "$WT" "$SHA" >/dev/null

cd "$WT/frontend"
[ ! -e .env.local ] || { echo ".env.local is committed at $SHA; refusing" >&2; exit 3; }
npm ci --no-audit --no-fund
npm run lint
npm test
NEXT_PUBLIC_API_URL="$API" NEXT_TELEMETRY_DISABLED=1 npm run build

# The bundle must carry the requested origin and not the dev fallback.
grep -rqF "$API" .next/static .next/server || { echo "API origin not found in the build" >&2; exit 4; }
if grep -rqF "http://localhost:8001" .next/static; then
  echo "dev fallback http://localhost:8001 found in client bundle" >&2; exit 4
fi

mkdir -p "$OUT"
rm -rf "$OUT/.next"
cp -a .next package.json package-lock.json next.config.ts public "$OUT/"
cat > "$OUT/release.json" <<JSON
{
  "component": "frontend",
  "commit": "$SHA",
  "build_id": "$(cat .next/BUILD_ID)",
  "next_public_api_url": "$API",
  "node": "$(node --version)",
  "npm": "$(npm --version)",
  "next": "$(node -p 'require("next/package.json").version')",
  "package_lock_sha256": "$(sha256sum package-lock.json | cut -d' ' -f1)",
  "built_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
JSON
echo "release build: $OUT"
cat "$OUT/release.json"

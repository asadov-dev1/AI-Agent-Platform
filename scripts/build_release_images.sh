#!/usr/bin/env bash
# Build the five application images from one committed revision, tagged by commit.
#
#   scripts/build_release_images.sh <commit> [version] [--no-cache]
#
# - Builds from a clean `git worktree` of <commit>, so uncommitted edits never
#   reach an image.
# - api, worker, beat, sandbox-worker and migrate all run the Dockerfile
#   `runtime` target (docker-compose.yml x-app-image). It is built ONCE and
#   tagged ai-agent-platform-<service>:<short-commit>, so all five are the same
#   image ID by construction.
# - Never tags :latest and never pushes: the images the running stack uses are
#   left untouched. Deploying is scripts/deploy.sh, separately approved.
# - Writes .release/images-<short>/release.json (image ID, labels, pip freeze
#   hash, dpkg list hash) so two builds can be compared.
# - Python dependencies come only from the committed, hash-pinned
#   requirements.lock. The build fails if the lock at <commit> is incomplete or
#   stale, if the image's installed set differs from it in any package or
#   version, or if `pip check` reports a broken dependency.
set -euo pipefail
cd "$(dirname "$0")/.."

COMMIT="${1:?usage: $0 <commit> [version] [--no-cache]}"
VERSION="${2:-}"
NOCACHE=""
for a in "$@"; do [ "$a" = "--no-cache" ] && NOCACHE="--no-cache"; done
[ "$VERSION" = "--no-cache" ] && VERSION=""

SHA="$(git rev-parse --verify "$COMMIT^{commit}")"
SHORT="${SHA:0:7}"
SERVICES=(api worker beat sandbox-worker migrate)
OUT="${OUT_DIR:-$PWD/.release/images-$SHORT}"

WT="$(mktemp -d)/src"
cleanup() { git worktree remove --force "$WT" >/dev/null 2>&1 || true; }
trap cleanup EXIT INT TERM
git worktree add --detach "$WT" "$SHA" >/dev/null

# Refuse to build from a commit whose lock is missing, unhashed or stale.
[ -f "$WT/requirements.lock" ] || { echo "no requirements.lock at $SHORT" >&2; exit 5; }
python3 "$WT/scripts/check_python_lock.py" --root "$WT" || exit 5

PRIMARY="ai-agent-platform-api:$SHORT"
docker build $NOCACHE --target runtime \
  --build-arg RELEASE_COMMIT="$SHA" --build-arg RELEASE_VERSION="$VERSION" \
  -t "$PRIMARY" "$WT"
for s in "${SERVICES[@]}"; do
  [ "$s" = api ] || docker tag "$PRIMARY" "ai-agent-platform-$s:$SHORT"
done

ID="$(docker image inspect -f '{{.Id}}' "$PRIMARY")"
LABEL_REV="$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$PRIMARY")"
[ "$LABEL_REV" = "$SHA" ] || { echo "revision label mismatch: '$LABEL_REV'" >&2; exit 4; }

# Contents fingerprint (bit-identical digests are not expected: apt and pip
# resolve at build time; these hashes show whether the installed set changed).
probe() { docker run --rm --network none --read-only --entrypoint sh "$PRIMARY" -c "$1"; }
FREEZE="$(probe 'pip freeze --all 2>/dev/null | sort')"
DPKG="$(probe "dpkg-query -W -f '\${Package}=\${Version}\n' | sort")"
APP_HASH="$(probe 'cd /app && find app alembic.ini -type f ! -name "*.pyc" | sort | xargs sha256sum | sha256sum | cut -d" " -f1')"
BUILD_COMMIT_ENV="$(probe 'echo "$BUILD_COMMIT"')"
probe 'python -m pip check' || { echo "pip check failed in $PRIMARY" >&2; exit 5; }
[ "$BUILD_COMMIT_ENV" = "$SHA" ] || { echo "BUILD_COMMIT env mismatch" >&2; exit 4; }

TAGS_JSON="$(for s in "${SERVICES[@]}"; do printf '"ai-agent-platform-%s:%s"\n' "$s" "$SHORT"; done | paste -sd, -)"
mkdir -p "$OUT"
printf '%s\n' "$FREEZE" > "$OUT/pip-freeze.txt"
printf '%s\n' "$DPKG" > "$OUT/dpkg.txt"
# Installed Python set must equal the lock exactly (no drift, nothing extra).
python3 "$WT/scripts/check_python_lock.py" --root "$WT" --installed "$OUT/pip-freeze.txt" || exit 5
cat > "$OUT/release.json" <<JSON
{
  "component": "backend-images",
  "commit": "$SHA",
  "version": "$VERSION",
  "image_id": "$ID",
  "tags": [$TAGS_JSON],
  "label_revision": "$LABEL_REV",
  "app_tree_sha256": "$APP_HASH",
  "requirements_lock_sha256": "$(sha256sum "$WT/requirements.lock" | cut -d' ' -f1)",
  "pip_freeze_sha256": "$(printf '%s\n' "$FREEZE" | sha256sum | cut -d' ' -f1)",
  "dpkg_sha256": "$(printf '%s\n' "$DPKG" | sha256sum | cut -d' ' -f1)",
  "base_image": "$(sed -n 's/^FROM \(python:[^ ]*\) AS runtime/\1/p' "$WT/Dockerfile")",
  "built_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
JSON
echo "built (not pushed): ${SERVICES[*]/#/ai-agent-platform-} @ $SHORT"
cat "$OUT/release.json"

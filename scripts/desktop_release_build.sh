#!/usr/bin/env bash
# Linux desktop release build (.deb only) from a committed revision.
#
#   scripts/desktop_release_build.sh <commit> <https-app-origin> [out-dir]
#
# - The supported Linux artifact is the .deb. AppImage is UNSUPPORTED/DEFERRED
#   for this release: run normally, it aborts on hosts that restrict
#   unprivileged user namespaces (Ubuntu 24.04+ default), and the only
#   workaround, --no-sandbox, disables the Chromium sandbox. That is not
#   acceptable for a shipped app. See docs/APPIMAGE_DEFERRED.md. The build
#   fails if any artifact other than the one .deb is produced.
# - Builds from a clean `git worktree` of <commit>, with `npm ci` from
#   clients/desktop/package-lock.json, and runs the desktop unit tests first.
# - The web origin is baked into the package (build/app-config.json); it must be
#   https://host[:port].
# - Checks the shipped security settings: the renderer runs with sandbox: true
#   and contextIsolation: true, nothing passes --no-sandbox, and the deb's
#   postinst makes chrome-sandbox setuid root (4755), which keeps the sandbox
#   working where unprivileged user namespaces are blocked.
# - Writes <out-dir>/release.json with the .deb's sha256. Nothing is published
#   (electron-builder --publish never).
set -euo pipefail
cd "$(dirname "$0")/.."

COMMIT="${1:?usage: $0 <commit> <https-app-origin> [out-dir]}"
APP="${2:?usage: $0 <commit> <https-app-origin> [out-dir]}"
APP="${APP%/}"
[[ "$APP" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] \
  || { echo "app origin must be https://host[:port] with no path (got: $APP)" >&2; exit 2; }

SHA="$(git rev-parse --verify "$COMMIT^{commit}")"
SHORT="${SHA:0:7}"
OUT="${3:-$PWD/.release/desktop-$SHORT}"
OUT="$(realpath -m -- "$OUT")"  # absolute: the build cd's into a temporary worktree
WT="$(mktemp -d)/desktop-src"
cleanup() { git worktree remove --force "$WT" >/dev/null 2>&1 || true; }
trap cleanup EXIT INT TERM
git worktree add --detach "$WT" "$SHA" >/dev/null

cd "$WT/clients/desktop"
TARGETS="$(node -p 'JSON.stringify(require("./package.json").build.linux.target)')"
[ "$TARGETS" = '["deb"]' ] || { echo "linux targets must be [\"deb\"] (got $TARGETS)" >&2; exit 3; }

npm ci --no-audit --no-fund
npm test
# dist:linux = build:config + electron-builder with the Linux-only install-dir
# productName (no whitespace; see test/release-config.test.js).
AI_AGENT_APP_URL="$APP" npm run dist:linux -- deb --publish never

shopt -s nullglob
ARTS=(dist/*.deb dist/*.AppImage dist/*.snap dist/*.rpm dist/*.tar.* dist/*.zip dist/*.pacman)
DEBS=(dist/*.deb)
[ "${#DEBS[@]}" -eq 1 ] && [ "${#ARTS[@]}" -eq 1 ] \
  || { echo "expected exactly one .deb and nothing else, got: ${ARTS[*]:-none}" >&2; exit 4; }
DEB="${DEBS[0]}"

# Security settings as shipped.
grep -q "contextIsolation: true, sandbox: true, nodeIntegration: false" main.js \
  || { echo "renderer webPreferences changed (sandbox/contextIsolation)" >&2; exit 5; }
if grep -rn -- "no-sandbox" main.js preload.js app-url.js build/app-config.json; then
  echo "--no-sandbox found in shipped files" >&2; exit 5
fi
CTRL="$(mktemp -d)"
dpkg-deb -e "$DEB" "$CTRL"
grep -q "chmod 4755" "$CTRL/postinst" \
  || { echo "deb postinst does not make chrome-sandbox setuid root" >&2; exit 5; }
[ "$(node -p 'require("./build/app-config.json").appUrl')" = "$APP" ] \
  || { echo "baked app origin mismatch" >&2; exit 5; }

# Package identity: no whitespace in any installed path (Chromium splits the
# sandbox helper path on it), the launcher shows the display name, and the
# desktop entry's StartupWMClass matches the window class Chromium sets.
if dpkg-deb -c "$DEB" | awk '{ $1=$2=$3=$4=$5=""; print }' | grep -E '^ *\./(opt|usr)/[^ ]* [^ ]' >/dev/null; then
  echo "an installed path contains whitespace" >&2; exit 6
fi
DESK="$(mktemp -d)"; dpkg-deb -x "$DEB" "$DESK"
ENTRY="$(ls "$DESK"/usr/share/applications/*.desktop)"
grep -qx 'Name=AI Agent Platform' "$ENTRY" || { echo "desktop entry Name is not the display name" >&2; exit 6; }
grep -qx "StartupWMClass=$(node -p 'require("./package.json").name')" "$ENTRY" \
  || { echo "desktop entry StartupWMClass does not match the executable name" >&2; exit 6; }
grep -q '^Exec=/opt/[^ ]*/ai-agent-platform-desktop %U$' "$ENTRY" || { echo "unexpected Exec line" >&2; exit 6; }

mkdir -p "$OUT"
cp "$DEB" "$OUT/"
DEB_NAME="$(basename "$DEB")"
cat > "$OUT/release.json" <<JSON
{
  "component": "desktop-linux",
  "commit": "$SHA",
  "version": "$(node -p 'require("./package.json").version')",
  "app_url": "$APP",
  "artifacts": [{"file": "$DEB_NAME", "sha256": "$(sha256sum "$DEB" | cut -d' ' -f1)"}],
  "unsupported_targets": ["AppImage"],
  "electron": "$(node -p 'require("electron/package.json").version')",
  "electron_builder": "$(node -p 'require("electron-builder/package.json").version')",
  "package_lock_sha256": "$(sha256sum package-lock.json | cut -d' ' -f1)",
  "built_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
JSON
echo "release build (not published): $OUT/$DEB_NAME"
cat "$OUT/release.json"

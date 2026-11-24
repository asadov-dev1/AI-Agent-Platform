#!/usr/bin/env bash
# Real Electron + real IPC/preload, in a DISPOSABLE container with NO keyring:
# the credential bridge must refuse to store (no plaintext fallback) and leave nothing on disk.
#
#   scripts/desktop_secure_store_verify.sh
#
# Uses the existing aiagent-desktop-verify:22.04-libs image and the pinned electron in
# clients/desktop/node_modules. The host's keyring, display and user data are never touched.
# NOT covered (needs a Secret Service session): a keyring-backed store/restore round trip.
set -euo pipefail
cd "$(dirname "$0")/.."
IMG="${DESK_VERIFY_IMAGE:-aiagent-desktop-verify:22.04-libs}"
if ! docker image inspect "$IMG" >/dev/null 2>&1; then  # hosted runners start without it
  docker build -q -t "$IMG" - <<'DOCKERFILE' >/dev/null
FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends xvfb xauth procps ca-certificates \
    libgtk-3-0 libnotify4 libnss3 libxss1 libxtst6 xdg-utils libatspi2.0-0 libuuid1 libsecret-1-0 libgbm1 libasound2 \
 && rm -rf /var/lib/apt/lists/*
DOCKERFILE
fi
ELEC="$(realpath clients/desktop/node_modules/electron/dist)"
APPDIR="$(realpath clients/desktop)"
for p in 3399 9334; do ! ss -ltn "( sport = :$p )" | grep -q LISTEN || { echo "port $p busy" >&2; exit 1; }; done
W="$(mktemp -d)"; chmod 755 "$W"
TOKEN="rt.MARKER-$(openssl rand -hex 12)"
cat > "$W/server.js" <<'JS'
require('http').createServer((q, s) => { s.setHeader('content-type', 'text/html'); s.end('<!doctype html><title>t</title><p>ok'); }).listen(3399, '127.0.0.1');
JS
cat > "$W/inner.sh" <<'IN'
id tester >/dev/null 2>&1 || useradd -m -u "${TESTER_UID:-1000}" tester
mkdir -p /w/ud && chown tester: /w/ud
echo "keyring daemons: $(command -v gnome-keyring-daemon kwalletd5 kwalletd6 | wc -l)"
su tester -c "ELECTRON_RUN_AS_NODE=1 /electron/electron /w/server.js" &
sleep 1
su tester -c "cd /tmp && AI_AGENT_APP_URL=http://127.0.0.1:3399 xvfb-run -a /electron/electron /app --user-data-dir=/w/ud --remote-debugging-port=9334" >/w/app.log 2>&1 &
for _ in $(seq 120); do [ -f /w/done ] && break; sleep 1; done
echo "userdata-files: $(cd /w/ud && find . -type f \( -name 'secure-store*' -o -name '*.tmp' \) | wc -l)"
echo "plaintext-token-in-userdata: $(grep -rlF "$(cat /w/token)" /w/ud 2>/dev/null | wc -l)"
echo FINISHED
IN
echo "$TOKEN" > "$W/token"
docker rm -f desk-secure >/dev/null 2>&1 || true
docker run -d --name desk-secure -e TESTER_UID="$(id -u)" --network host --memory 2g --cap-add SYS_ADMIN --security-opt seccomp=unconfined \
  -v "$ELEC:/electron:ro" -v "$APPDIR:/app:ro" -v "$W:/w" "$IMG" bash /w/inner.sh >/dev/null
trap 'docker rm -f desk-secure >/dev/null 2>&1 || true; rm -rf "$W"' EXIT
node scripts/desktop_secure_store_cdp.mjs 9334 "$TOKEN" | tee "$W/cdp.txt"
touch "$W/done"
for _ in $(seq 60); do docker logs desk-secure 2>&1 | grep -q '^FINISHED' && break; sleep 1; done
docker logs desk-secure 2>&1 | grep -E '^(keyring daemons|userdata-files|plaintext-token-in-userdata)'
# verdict
grep -q 'RESULT get-after-set null' "$W/cdp.txt" && docker logs desk-secure 2>&1 | grep -q '^userdata-files: 0' \
  && docker logs desk-secure 2>&1 | grep -q '^plaintext-token-in-userdata: 0' \
  && grep -q 'RESULT localStorage-has-token false' "$W/cdp.txt" && echo "VERDICT PASS: no keyring -> nothing stored, nothing readable, nothing on disk" \
  || { echo "VERDICT FAIL"; exit 1; }

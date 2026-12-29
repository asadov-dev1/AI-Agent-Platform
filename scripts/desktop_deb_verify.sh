#!/usr/bin/env bash
# Linux desktop .deb lifecycle verification in a DISPOSABLE container.
#
#   scripts/desktop_deb_verify.sh <deb-0.1.0> <frontend-release-dir>
#
# Needs the isolated E2E stack's database (scripts/e2e_stack.sh up) but starts its
# OWN API on 127.0.0.1:8111 with CORS for https://app.test:8443, and `next start`
# of the frontend release build (built with API https://api.test:8444, see
# scripts/frontend_release_build.sh) on 127.0.0.1:3101. A throwaway CA is created
# per run and trusted only inside the container user's NSS db. The container
# (ubuntu:22.04, host network, 2 GiB) installs the deb with apt, launches the app
# under Xvfb as uid 1000 with a remote-debugging port, signs in over CDP, upgrades
# to a repacked 0.1.1 (control Version only; user data hashes must not change),
# signs in again, and purges. The host's own app and user data are never touched.
set -euo pipefail
cd "$(dirname "$0")/.."
DEB="$(realpath "${1:?deb}")"; FE="$(realpath "${2:?frontend release dir}")"
W="$PWD/.e2e/desktop-verify"; rm -rf "$W"; mkdir -p "$W/tls" "$W/debs"; chmod 700 "$W"
for p in 8443 8444 8111 3101 9333; do
  ! ss -ltn "( sport = :$p )" | grep -q LISTEN || { echo "port $p busy" >&2; exit 1; }
done
# throwaway TLS
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=e2e-desktop-ca -keyout "$W/tls/ca.key" -out "$W/tls/ca.pem" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj /CN=app.test -keyout "$W/tls/srv.key" -out "$W/tls/srv.csr" 2>/dev/null
printf 'subjectAltName=DNS:app.test,DNS:api.test\n' > "$W/tls/ext"
openssl x509 -req -in "$W/tls/srv.csr" -CA "$W/tls/ca.pem" -CAkey "$W/tls/ca.key" -CAcreateserial -days 1 -extfile "$W/tls/ext" -out "$W/tls/srv.pem" 2>/dev/null
cat "$W/tls/srv.pem" "$W/tls/srv.key" > "$W/tls/bundle.pem"
# 0.1.1: same payload, bumped control version
cp "$DEB" "$W/debs/app_0.1.0.deb"
X="$(mktemp -d)"; dpkg-deb -R "$DEB" "$X"; sed -i 's/^Version: .*/Version: 0.1.1/' "$X/DEBIAN/control"
dpkg-deb --root-owner-group -b "$X" "$W/debs/app_0.1.1.deb" >/dev/null; rm -rf "$X"
PIDS=()
cleanup() { docker logs desk-verify >"$W/container.log" 2>&1 || true; for p in "${PIDS[@]:-}"; do kill "$p" 2>/dev/null || true; done; docker rm -f desk-verify >/dev/null 2>&1 || true; }
trap cleanup EXIT
# isolated API + frontend
( . scripts/e2e_env.sh; export CORS_ALLOWED_ORIGINS=https://app.test:8443
  # The app reaches the API as api.test:8444 over the socat TLS proxy; the
  # repository .env (when present on a developer host) may allow only
  # localhost/127.0.0.1, which makes TrustedHostMiddleware reject it.
  export TRUSTED_HOSTS="api.test,localhost,127.0.0.1"
  exec "${PYTHON:-.venv/bin/python}" -m uvicorn app.main:app --host 127.0.0.1 --port 8111 ) >"$W/api.log" 2>&1 & PIDS+=($!)
[ -d "$FE/node_modules" ] || (cd "$FE" && npm ci --omit=dev --no-audit --no-fund >/dev/null 2>&1)
( cd "$FE" && exec node node_modules/next/dist/bin/next start -H 127.0.0.1 -p 3101 ) >"$W/fe.log" 2>&1 & PIDS+=($!)
for _ in $(seq 90); do curl -fsS http://127.0.0.1:8111/health >/dev/null 2>&1 && curl -fsS http://127.0.0.1:3101/login -o /dev/null 2>&1 && break; sleep 1; done
curl -fsS http://127.0.0.1:8111/health >/dev/null && curl -fsS http://127.0.0.1:3101/login -o /dev/null
U="desk_$(date +%s)"; P="pw-$(openssl rand -hex 8)"; printf '%s\n%s\n' "$U" "$P" > "$W/cred"; chmod 600 "$W/cred"
curl -fsS -X POST http://127.0.0.1:8111/api/v1/auth/register -H 'content-type: application/json' -d "{\"username\":\"$U\",\"password\":\"$P\"}" >/dev/null
cat > "$W/inner.sh" <<'IN'
set -u
step() { echo "STEP $*"; }
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null; apt-get install -y -qq --no-install-recommends xvfb xauth socat libnss3-tools ca-certificates procps psmisc >/dev/null
# The app user must be able to read the bind-mounted work dir (mode 700, owned by the invoking user):
# use the invoking uid (1000 on a workstation, 1001 on GitHub-hosted runners).
id tester >/dev/null 2>&1 || useradd -m -u "${TESTER_UID:-1000}" tester
install -d -o tester -g tester /home/tester/.pki/nssdb
su tester -c "certutil -d sql:/home/tester/.pki/nssdb -N --empty-password && certutil -d sql:/home/tester/.pki/nssdb -A -t C,, -n ca -i /w/tls/ca.pem"
socat OPENSSL-LISTEN:8443,cert=/w/tls/bundle.pem,verify=0,fork,reuseaddr TCP:127.0.0.1:3101 & 
socat OPENSSL-LISTEN:8444,cert=/w/tls/bundle.pem,verify=0,fork,reuseaddr TCP:127.0.0.1:8111 &
sleep 1
hashes() { (cd /home/tester/.config && find . -type f \( -name Cookies -o -path '*Local Storage*' -o -name marker \) -exec sha256sum {} + | sort -k2); }
launch() {
  su tester -c "cd /tmp && xvfb-run -a -s '-screen 0 1280x800x24' ai-agent-platform-desktop --remote-debugging-port=9333" >/w/app.log 2>&1 &
  APP=$!; sleep 1
}
stop() { pkill -TERM -u tester -f ai-agent-platform-desktop; for _ in $(seq 20); do pgrep -u tester -f ai-agent-platform-desktop >/dev/null || break; sleep 0.5; done; }
step "install 0.1.0"
apt-get install -y -qq /w/debs/app_0.1.0.deb >/dev/null && echo "RESULT install ok"
echo "RESULT sandbox-mode $(stat -c '%a %U' '/opt/AI-Agent-Platform/chrome-sandbox')"
echo "RESULT unresolved-libs $(ldd '/opt/AI-Agent-Platform/ai-agent-platform-desktop' | grep -c 'not found')"
test -f /usr/share/applications/ai-agent-platform-desktop.desktop && echo "RESULT desktop-file ok"
E=/usr/share/applications/ai-agent-platform-desktop.desktop
echo "RESULT desktop-name $(sed -n 's/^Name=//p' $E)"
echo "RESULT desktop-wmclass $(sed -n 's/^StartupWMClass=//p' $E)"
EXEC="$(sed -n 's/^Exec=\([^ ]*\) .*/\1/p' $E)"; test -x "$EXEC" && echo "RESULT desktop-exec-exists $EXEC" || echo "RESULT desktop-exec MISSING $EXEC"
echo "RESULT installed-paths-with-whitespace $(dpkg -L ai-agent-platform-desktop | grep -c ' ')"
echo "RESULT usr-bin-link $(readlink -f /usr/bin/ai-agent-platform-desktop)"
step "launch + sign in"
launch
echo "SIGNIN1 ready"; touch /w/ready1; while [ ! -f /w/done1 ]; do sleep 1; done
echo "RESULT no-sandbox-flag-in-cmdlines $(ps -u tester -o args= | grep -c -- '--no-sandbox')"
echo "RESULT sandboxed-renderers $(ps -u tester -o args= | grep -c -- '--type=renderer')"
mkdir -p /home/tester/.config/ai-agent-platform-desktop; echo keep > /home/tester/.config/ai-agent-platform-desktop/marker; chown tester: /home/tester/.config/ai-agent-platform-desktop/marker
stop; echo "RESULT clean-shutdown leftover=$(pgrep -u tester -c -f ai-agent-platform-desktop || true)"
hashes > /w/h1; echo "RESULT hashed-files $(wc -l < /w/h1)"
step "upgrade 0.1.1"
apt-get install -y -qq /w/debs/app_0.1.1.deb 2>&1 | tail -1; echo "RESULT version $(dpkg-query -W -f='${Version}' ai-agent-platform-desktop)"
hashes > /w/h2; cmp -s /w/h1 /w/h2 && echo "RESULT user-data-preserved ok" || echo "RESULT user-data-preserved CHANGED"
echo "RESULT sandbox-mode-after-upgrade $(stat -c '%a %U' '/opt/AI-Agent-Platform/chrome-sandbox')"
launch; touch /w/ready2; while [ ! -f /w/done2 ]; do sleep 1; done; stop
step "purge"
apt-get purge -y -qq ai-agent-platform-desktop >/dev/null
for f in '/opt/AI-Agent-Platform' /usr/bin/ai-agent-platform-desktop /usr/share/applications/ai-agent-platform-desktop.desktop; do test -e "$f" && echo "RESULT purge LEFTOVER $f" || echo "RESULT purge removed $f"; done
test -f /home/tester/.config/ai-agent-platform-desktop/marker && echo "RESULT user-data-after-purge kept"
echo FINISHED
IN
docker rm -f desk-verify >/dev/null 2>&1 || true
# The Chromium sandbox (setuid helper or userns) must create PID/net namespaces;
# Docker's default seccomp/caps forbid that, so this DISPOSABLE container gets
# CAP_SYS_ADMIN and unconfined seccomp. The app itself still runs sandboxed
# (nothing passes --no-sandbox; the result lines below check the cmdlines).
docker run -d --name desk-verify -e TESTER_UID="$(id -u)" --network host --memory 2g --cap-add SYS_ADMIN --security-opt seccomp=unconfined --add-host app.test:127.0.0.1 --add-host api.test:127.0.0.1 \
  -v "$W:/w" "${DESK_VERIFY_IMAGE:-ubuntu:22.04}" bash /w/inner.sh >/dev/null
signin() { local n=$1; for _ in $(seq 120); do [ -f "$W/ready$n" ] && break; sleep 1; done
  local rc=0
  node scripts/desktop_cdp_signin.mjs 9333 "$W/cred" | tee -a "$W/signin.log" | sed "s/^/SIGNIN$n /" || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "RESULT signin$n-FAILED exit=$rc"
    echo "--- app.log ---"; tail -n 60 "$W/app.log" 2>/dev/null || true
    echo "--- container output ---"; docker logs desk-verify 2>&1 | tail -n 100 || true
    exit "$rc"
  fi
  touch "$W/done$n"; }
signin 1; signin 2
for _ in $(seq 120); do docker logs desk-verify 2>&1 | grep -q '^FINISHED' && break; sleep 1; done
docker logs desk-verify >"$W/container.log" 2>&1; grep -E "^(STEP|RESULT)" "$W/container.log" | tee "$W/results.txt"

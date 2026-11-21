#!/usr/bin/env bash
# C4 verification through the REAL sandbox-worker execution path (disposable stack).
#
#   scripts/c4_worker_verify.sh [--image IMG]     (default: ai-agent-platform-api:drill-<HEAD>)
#
# Own internal network, PostgreSQL, Redis, docker-socket-proxy (same pinned image and
# allow-list as docker-compose.yml) and a sandbox-worker container running the given
# image's Celery worker on the `sandbox` queue with SANDBOX_INSTANCE_ID=c4verify-<pid>.
# Sandbox ids start at 2000000000 so no other deployment's rows collide.
# Jobs are enqueued with Celery exactly as the API does; the worker launches the
# sandbox containers through the proxy. Nothing is published on the host.
#
#   T1  Node job reports from inside: uid/gid, all capability sets, NoNewPrivs,
#       Seccomp mode, AppArmor label, rootfs/workspace write and exec denials
#   T2  host-side /proc/<pid> inspection of a live worker-launched Node process,
#       then the execution timeout: status timed_out, sandbox_timed_out event,
#       container removed, workspace removed
#   T3  orphan reaper on a deliberately abandoned container (removed) while an
#       ACTIVE worker job, another deployment's container and an unrelated
#       container exist (none removed); an abandoned 'running' row is failed
# Does not load, reload or modify any AppArmor profile or host service.
set -uo pipefail
cd "$(dirname "$0")/.."
IMG="ai-agent-platform-api:drill-$(git rev-parse --short HEAD)"
[ "${1:-}" = "--image" ] && IMG="$2"
docker image inspect "$IMG" >/dev/null 2>&1 || { echo "image $IMG missing (build: docker build --target runtime -t $IMG .)" >&2; exit 2; }
PY="${DRILL_PYTHON:-.venv/bin/python}"
ID="aiagent-c4verify-$$"; INST="c4verify-$$"; NET="$ID-net"; SUB=10.213.78
PG="$SUB.10"; RD="$SUB.11"; PX="$SUB.12"
WORK="$(mktemp -d)"; chmod 700 "$WORK"
WSROOT="$WORK/workspaces"; mkdir -m 700 "$WSROOT"
declare -a RESULTS=()
note() { RESULTS+=("$1|$2"); echo "  $1  $2"; }
summary() { echo; echo "== summary"; for r in "${RESULTS[@]}"; do printf '  %-5s %s\n' "${r%%|*}" "${r#*|}"; done; }
die() { echo "  FAIL  $*" >&2; RESULTS+=("FAIL|$*"); summary; exit 1; }
cleanup() {
  docker ps -aq --filter "label=ai-agent.sandbox.instance=$INST" | xargs -r docker rm -f >/dev/null 2>&1
  docker ps -aq --filter "label=ai-agent.sandbox.instance=other-$INST" | xargs -r docker rm -f >/dev/null 2>&1
  docker rm -f "$ID-worker" "$ID-proxy" "$ID-pg" "$ID-redis" "$ID-unrelated" >/dev/null 2>&1
  docker network rm "$NET" >/dev/null 2>&1; rm -rf "$WORK"
}
trap cleanup EXIT

rand() { "$PY" -c "import secrets;print(secrets.token_hex($1))"; }
PW=$(rand 16)
sed -E "s/^([A-Z0-9_]+)='(.*)'$/\1=\2/; s/^([A-Z0-9_]+)=\"(.*)\"$/\1=\2/" .env.example > "$WORK/env"; chmod 600 "$WORK/env"
cat >> "$WORK/env" <<EOF
ENVIRONMENT=development
APP_SECRET_KEY=$(rand 32)
OPENROUTER_API_KEY=c4-verify-placeholder-not-a-real-key
DATABASE_URL=postgresql+asyncpg://aiagent:$PW@$PG:5432/drill
REDIS_URL=redis://$RD:6379/0
CELERY_BROKER_URL=redis://$RD:6379/1
DOCKER_HOST=tcp://$PX:2375
SANDBOX_WORKSPACE_ROOT=$WSROOT
SANDBOX_SECCOMP_PROFILE=/etc/docker/seccomp-profile.json
SANDBOX_APPARMOR_PROFILE=docker-sandbox
SANDBOX_INSTANCE_ID=$INST
SANDBOX_REAPER_GRACE_SECONDS=60
EOF

echo "== disposable stack ($IMG, instance $INST)"
docker network create --internal --subnet "$SUB.0/24" --label purpose=c4-verify "$NET" >/dev/null || die "network"
docker run -d --name "$ID-pg" --network "$NET" --ip "$PG" --label purpose=c4-verify --memory 512m \
  -e POSTGRES_USER=aiagent -e POSTGRES_PASSWORD="$PW" -e POSTGRES_DB=drill \
  --tmpfs /var/lib/postgresql/data:rw,size=512m ai-agent-platform-postgres:16-pgvector >/dev/null
docker run -d --name "$ID-redis" --network "$NET" --ip "$RD" --label purpose=c4-verify redis:7-alpine >/dev/null
# Same image and allow-list as docker-compose.yml's docker-socket-proxy.
docker run -d --name "$ID-proxy" --network "$NET" --ip "$PX" --label purpose=c4-verify \
  -e CONTAINERS=1 -e IMAGES=1 -e POST=1 -e ALLOW_START=1 -e ALLOW_STOP=1 -e EXEC=0 -e ALLOW_RESTARTS=0 \
  -e INFO=1 -e NETWORKS=0 -e VOLUMES=0 -e BUILD=0 -e SYSTEM=0 -e SECRETS=0 -e SWARM=0 \
  -v /var/run/docker.sock:/var/run/docker.sock:ro --read-only --tmpfs /tmp --tmpfs /run --tmpfs /var/lib/haproxy \
  tecnativa/docker-socket-proxy:v0.5.0 >/dev/null
q() { docker exec -i "$ID-pg" psql -U aiagent -d drill -At -v ON_ERROR_STOP=1 -c "$1"; }
for _ in $(seq 60); do q 'select 1' >/dev/null 2>&1 && break; sleep 1; done; sleep 2
for _ in $(seq 30); do q 'select 1' >/dev/null 2>&1 && break; sleep 1; done
docker run --rm --network "$NET" --env-file "$WORK/env" --entrypoint python "$IMG" -m alembic upgrade head > "$WORK/mig.log" 2>&1 \
  || { tail -5 "$WORK/mig.log"; die "migrate"; }
q "insert into users (username, password_hash, is_active, role) values ('c4_user','!x',true,'user');
   insert into workspaces (owner_id, name) select id, 'c4' from users;
   insert into projects (workspace_id, owner_id, name) select w.id, w.owner_id, 'c4' from workspaces w;
   alter sequence sandboxes_id_seq restart with 2000000000;" >/dev/null || die "seed"
start_worker() {
  docker rm -f "$ID-worker" >/dev/null 2>&1
  docker run -d --name "$ID-worker" --network "$NET" --label purpose=c4-verify --env-file "$WORK/env" \
    -v "$WSROOT:$WSROOT" --user 1000:1000 "$IMG" \
    python -m celery -A app.workers.celery_app.celery_app worker -Q sandbox --loglevel=info --concurrency 3 >/dev/null
  for _ in $(seq 60); do docker logs "$ID-worker" 2>&1 | grep -q "ready\." && break; sleep 1; done
}
start_worker
docker logs "$ID-worker" 2>&1 | grep -q "ready\." && note PASS "sandbox-worker ready (Celery, queue sandbox, via socket proxy)" || { docker logs "$ID-worker" 2>&1 | tail -15; die "worker start"; }

new_sandbox() {  # <runtime> <timeout_s> <code-file> [status] -> id
  local code; code=$(cat "$3")
  printf '%s' "$code" > "$WORK/code.txt"
  docker cp "$WORK/code.txt" "$ID-pg:/tmp/code.txt" >/dev/null
  q "insert into sandboxes (project_id, user_id, status, runtime, command, files, environment, timeout_seconds,
       memory_limit_mb, cpu_limit, max_output_bytes)
     select p.id, p.owner_id, '${4:-queued}', '$1', pg_read_file('/tmp/code.txt'), '{}'::jsonb, '{}'::jsonb, $2, 256, 0.5, 65536
     from projects p limit 1 returning id" 2>/dev/null | head -1
}
enqueue() { docker exec "$ID-worker" python -c "from app.workers.tasks import process_sandbox; process_sandbox.apply_async(args=[$1], queue='sandbox')" >/dev/null; }
status_of() { q "select status from sandboxes where id=$1"; }
wait_terminal() { for _ in $(seq "${2:-120}"); do case "$(status_of "$1")" in completed|failed|timed_out|terminated) return 0;; esac; sleep 1; done; return 1; }
containers_of() { docker ps -a --filter "label=ai-agent.sandbox.instance=$INST" --filter "name=ai-agent-sandbox-$1-" --format '{{.Names}}'; }

echo "== T1 Node confinement reported from inside a worker-launched sandbox"
cat > "$WORK/probe.js" <<'JS'
const fs = require('fs'); const st = fs.readFileSync('/proc/self/status', 'utf8');
const g = k => ((st.match(new RegExp('^' + k + ':\\s*(.*)$', 'm')) || [])[1] || '').trim();
const rd = p => { try { return fs.readFileSync(p, 'utf8').replace(/\0/g, '').trim(); } catch (e) { return 'ERR ' + e.code; } };
const t = {};
try { fs.writeFileSync('/etc/c4probe', '1'); t.rootfs_write = 'ALLOWED'; } catch (e) { t.rootfs_write = e.code; }
try { fs.writeFileSync(process.cwd() + '/c4probe', '1'); t.workspace_write = 'ALLOWED'; } catch (e) { t.workspace_write = e.code; }
try { require('child_process').execFileSync('/bin/sh', ['-c', 'true']); t.exec_sh = 'ALLOWED'; } catch (e) { t.exec_sh = e.code || ('status ' + e.status); }
try { t.net_ifaces = Object.keys(require('os').networkInterfaces()).join(','); } catch (e) { t.net_ifaces = 'DENIED ' + (e.info && e.info.syscall); }
console.log(JSON.stringify({ uid: g('Uid'), gid: g('Gid'), capinh: g('CapInh'), capprm: g('CapPrm'), capeff: g('CapEff'),
  capbnd: g('CapBnd'), capamb: g('CapAmb'), nnp: g('NoNewPrivs'), seccomp: g('Seccomp'),
  aa: rd('/proc/self/attr/current'), aa2: rd('/proc/self/attr/apparmor/current'), ...t }));
JS
S1=$(new_sandbox node 30 "$WORK/probe.js"); [ -n "$S1" ] || die "insert sandbox"
enqueue "$S1"; wait_terminal "$S1" 90 || die "T1 job did not finish (status $(status_of "$S1"))"
OUT=$(q "select coalesce(stdout,'') from sandboxes where id=$S1"); ERR=$(q "select coalesce(stderr,'')||' exit='||coalesce(exit_code::text,'') from sandboxes where id=$S1")
echo "      job $S1 status=$(status_of "$S1") stdout=$OUT"
[ "$(status_of "$S1")" = completed ] || die "T1 status $(status_of "$S1"): $ERR"
chk() { "$PY" -c "import json,sys; d=json.loads(sys.argv[1]); sys.exit(0 if ($1) else 1)" "$OUT"; }
chk "d['uid'].split()==['1000']*4 and d['gid'].split()==['1000']*4" && note PASS "T1 uid/gid 1000 (real/effective/saved/fs)" || note FAIL "T1 uid/gid: $OUT"
chk "all(int(d[k],16)==0 for k in ('capinh','capprm','capeff','capbnd','capamb'))" && note PASS "T1 all five capability sets zero" || note FAIL "T1 capabilities: $OUT"
chk "d['nnp']=='1'" && note PASS "T1 NoNewPrivs=1" || note FAIL "T1 NoNewPrivs: $OUT"
chk "d['seccomp']=='2'" && note PASS "T1 Seccomp=2 (filter)" || note FAIL "T1 seccomp: $OUT"
if chk "d['aa'].startswith('docker-sandbox') and '(enforce)' in d['aa']"; then note PASS "T1 AppArmor label readable inside: docker-sandbox (enforce)"
elif chk "d['aa']=='ERR EACCES'"; then note INFO "T1 /proc/self/attr/current not readable inside the sandbox (EACCES under the profile); label verified host-side in T2"
else note FAIL "T1 AppArmor: $OUT"; fi
chk "d['rootfs_write'] in ('EROFS','EACCES') and d['workspace_write'] in ('EROFS','EACCES')" && note PASS "T1 rootfs and workspace writes denied" || note FAIL "T1 writes: $OUT"
chk "d['exec_sh']!='ALLOWED'" && note PASS "T1 exec of /bin/sh denied ($("$PY" -c "import json,sys;print(json.loads(sys.argv[1])['exec_sh'])" "$OUT"))" || note FAIL "T1 exec allowed: $OUT"
chk "d['net_ifaces'] in ('lo','') or d['net_ifaces'].startswith('DENIED')" && note PASS "T1 network: $("$PY" -c "import json,sys;print(json.loads(sys.argv[1])['net_ifaces'] or 'none')" "$OUT") (container --network none)" || note FAIL "T1 network: $OUT"

echo "== T2 host-side inspection of a live Node sandbox, then a real timeout"
echo 'setInterval(() => {}, 1000); while (true) {}' > "$WORK/spin.js"
S2=$(new_sandbox node 10 "$WORK/spin.js"); enqueue "$S2"
for _ in $(seq 60); do C2=$(containers_of "$S2"); [ -n "$C2" ] && [ "$(docker inspect -f '{{.State.Running}}' "$C2" 2>/dev/null)" = true ] && break; sleep 0.5; done
[ -n "${C2:-}" ] || die "T2 container never started"
HPID=$(docker inspect -f '{{.State.Pid}}' "$C2")
NPID=$(pgrep -P "$HPID" -f /usr/local/bin/node | head -1); NPID=${NPID:-$HPID}
echo "      container $C2, host pid of node: $NPID ($(tr '\0' ' ' < /proc/$NPID/cmdline | cut -c1-40))"
AA_HOST=$(cat /proc/$NPID/attr/current 2>/dev/null | tr -d '\0'); AA_HOST2=$(cat /proc/$NPID/attr/apparmor/current 2>/dev/null | tr -d '\0')
[[ "$AA_HOST" == "docker-sandbox (enforce)" && "$AA_HOST2" == "docker-sandbox (enforce)" ]] \
  && note PASS "T2 host /proc/$NPID/attr/{current,apparmor/current}: docker-sandbox (enforce)" || note FAIL "T2 host AppArmor label: '$AA_HOST' / '$AA_HOST2'"
ST=$(grep -E '^(Uid|Gid|CapEff|CapPrm|CapBnd|NoNewPrivs|Seccomp):' /proc/$NPID/status | tr -s '\t ' ' ' | paste -sd';')
echo "      host view: $ST"
echo "$ST" | grep -q "Uid: 1000 1000 1000 1000" && echo "$ST" | grep -q "CapEff: 0000000000000000" && echo "$ST" | grep -q "CapBnd: 0000000000000000" \
  && echo "$ST" | grep -q "NoNewPrivs: 1" && echo "$ST" | grep -q "Seccomp: 2" \
  && note PASS "T2 host /proc/$NPID/status: uid 1000, CapEff/CapBnd 0, NoNewPrivs 1, Seccomp 2" || note FAIL "T2 host status: $ST"
docker inspect -f '{{.HostConfig.NetworkMode}} ro={{.HostConfig.ReadonlyRootfs}} {{.HostConfig.SecurityOpt}}' "$C2" | sed 's/^/      inspect: /' | cut -c1-200
T0=$(date +%s)
wait_terminal "$S2" 120 || die "T2 never reached a terminal status"
[ "$(status_of "$S2")" = timed_out ] && note PASS "T2 status timed_out after $(( $(date +%s) - T0 ))s more (timeout 10s)" || note FAIL "T2 status $(status_of "$S2")"
[ "$(q "select count(*) from sandbox_events where sandbox_id=$S2 and event_type='sandbox_timed_out'")" = 1 ] && note PASS "T2 sandbox_timed_out event persisted" || note FAIL "T2 event missing"
sleep 2; [ -z "$(docker ps -aq --filter "name=$C2")" ] && note PASS "T2 timed-out container removed" || note FAIL "T2 container $C2 still exists"
[ -z "$(ls -A "$WSROOT" | grep "^sandbox_${S2}_")" ] && note PASS "T2 workspace removed" || note FAIL "T2 workspace left: $(ls "$WSROOT")"

echo "== T3 orphan reaper: abandoned removed; active, other deployment and unrelated untouched"
echo 'setTimeout(() => console.log("done"), 280000);' > "$WORK/long.js"
S3=$(new_sandbox node 300 "$WORK/long.js"); enqueue "$S3"          # ACTIVE real worker job
for _ in $(seq 60); do C3=$(containers_of "$S3"); [ -n "$C3" ] && break; sleep 0.5; done
[ -n "${C3:-}" ] || die "T3 active job container never started"
echo 'x' > "$WORK/dummy.js"
S4=$(new_sandbox node 5 "$WORK/dummy.js" completed)                 # its container was abandoned
q "update sandboxes set started_at = now(), completed_at = now() where id=$S4" >/dev/null
ORPHAN="ai-agent-sandbox-$S4-$(rand 6)"
docker run -d --name "$ORPHAN" --label "ai-agent.sandbox.instance=$INST" --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --security-opt apparmor=docker-sandbox --user 1000:1000 --entrypoint /usr/local/bin/node \
  node:20-slim -e 'setInterval(()=>{},1000)' >/dev/null || die "start abandoned container"
OTHER="ai-agent-sandbox-$S4-$(rand 6)"                                # another deployment, same id
docker run -d --name "$OTHER" --label "ai-agent.sandbox.instance=other-$INST" --label purpose=c4-verify --network none --read-only \
  --cap-drop ALL --user 1000:1000 --entrypoint /usr/local/bin/node node:20-slim -e 'setInterval(()=>{},1000)' >/dev/null
UNREL="$ID-unrelated"
docker run -d --name "$UNREL" --label purpose=c4-verify --network none --read-only --cap-drop ALL --user 1000:1000 \
  --entrypoint /usr/local/bin/node node:20-slim -e 'setInterval(()=>{},1000)' >/dev/null
S5=$(new_sandbox node 5 "$WORK/dummy.js" running)                   # row abandoned by a dead worker
q "update sandboxes set started_at = now() - interval '10 minutes', updated_at = now() - interval '10 minutes' where id=$S5" >/dev/null
echo "      waiting 70 s: the abandoned container must be older than timeout (5 s) + grace (60 s)"
sleep 70
# No result backend in this stack: enqueue, then poll the observable outcome.
docker exec "$ID-worker" python -c "from app.workers.tasks import reap_orphan_sandboxes as r; r.apply_async(queue='sandbox')" >/dev/null 2>&1
for _ in $(seq 45); do [ -z "$(docker ps -aq --filter "name=^/$ORPHAN$")" ] && [ "$(status_of "$S5")" = failed ] && break; sleep 1; done
echo "      worker log: $(docker logs "$ID-worker" 2>&1 | grep -o 'reap_orphan_sandboxes\[[^]]*\] succeeded[^}]*}' | tail -1)"
[ -z "$(docker ps -aq --filter "name=^/$ORPHAN$")" ] && note PASS "T3 abandoned container removed by the reaper" || note FAIL "T3 abandoned container still present"
[ "$(docker inspect -f '{{.State.Running}}' "$C3" 2>/dev/null)" = true ] && [ "$(status_of "$S3")" = running ] && note PASS "T3 active worker job untouched (container running, row running)" || note FAIL "T3 active job disturbed ($(status_of "$S3"))"
[ "$(docker inspect -f '{{.State.Running}}' "$OTHER" 2>/dev/null)" = true ] && note PASS "T3 other deployment's same-id container untouched (instance scoping)" || note FAIL "T3 other deployment's container removed"
[ "$(docker inspect -f '{{.State.Running}}' "$UNREL" 2>/dev/null)" = true ] && note PASS "T3 unrelated container untouched" || note FAIL "T3 unrelated container removed"
[ "$(status_of "$S5")" = failed ] && note PASS "T3 abandoned 'running' row failed by the reaper" || note FAIL "T3 abandoned row status $(status_of "$S5")"
docker rm -f "$OTHER" >/dev/null 2>&1

echo "== T4 worker killed (SIGKILL) mid-job: redelivery is a no-op, reaper recovers row/container/workspace"
echo 'while (true) {}' > "$WORK/busy.js"
S6=$(new_sandbox node 5 "$WORK/busy.js"); enqueue "$S6"
for _ in $(seq 60); do C6=$(containers_of "$S6"); [ -n "$C6" ] && [ "$(docker inspect -f '{{.State.Running}}' "$C6" 2>/dev/null)" = true ] && break; sleep 0.5; done
[ -n "${C6:-}" ] || die "T4 job container never started"
sleep 1; docker kill -s KILL "$ID-worker" >/dev/null
sleep 8   # well past the 5 s timeout the dead worker can no longer enforce
[ "$(status_of "$S6")" = running ] && [ "$(docker inspect -f '{{.State.Running}}' "$C6" 2>/dev/null)" = true ] \
  && note PASS "T4 after SIGKILL: row stuck 'running', container still running past its timeout (orphan created)" \
  || note FAIL "T4 unexpected state after kill: row $(status_of "$S6")"
start_worker; sleep 5
docker logs "$ID-worker" 2>&1 | grep -q "ready\." && note PASS "T4 replacement worker ready" || die "T4 worker restart"
[ "$(containers_of "$S6" | wc -l)" = 1 ] && note PASS "T4 redelivered task did not start a second container (no duplicate execution)" \
  || note FAIL "T4 containers for $S6: $(containers_of "$S6" | paste -sd' ')"
echo "      waiting 62 s for timeout (5 s) + grace (60 s)"
sleep 62
docker exec "$ID-worker" python -c "from app.workers.tasks import reap_orphan_sandboxes as r; r.apply_async(queue='sandbox')" >/dev/null 2>&1
for _ in $(seq 30); do [ "$(status_of "$S6")" = failed ] && [ -z "$(docker ps -aq --filter "name=^/$C6$")" ] && break; sleep 1; done
[ "$(status_of "$S6")" = failed ] && note PASS "T4 stuck row failed by the reaper" || note FAIL "T4 row status $(status_of "$S6")"
[ -z "$(docker ps -aq --filter "name=^/$C6$")" ] && note PASS "T4 orphaned container removed" || note FAIL "T4 container $C6 still present"
# Workspaces are reaped by age (SANDBOX_MAX_TIMEOUT_SECONDS 300 + grace 60): a directory
# cannot be mapped to a live timeout safely, so the reaper uses the maximum.
W6=$(ls -d "$WSROOT"/sandbox_${S6}_* 2>/dev/null | head -1)
if [ -n "$W6" ]; then
  AGE=$(( $(date +%s) - $(stat -c %Y "$W6") ))
  note INFO "T4 workspace kept by design after the row/container recovery (age ${AGE}s < 360s)"
  [ "$AGE" -lt 365 ] && { echo "      waiting $((365 - AGE)) s for the workspace age threshold"; sleep $((365 - AGE)); }
  docker exec "$ID-worker" python -c "from app.workers.tasks import reap_orphan_sandboxes as r; r.apply_async(queue='sandbox')" >/dev/null 2>&1
  for _ in $(seq 30); do [ -d "$W6" ] || break; sleep 1; done
fi
[ -z "$(ls -A "$WSROOT" | grep "^sandbox_${S6}_")" ] && note PASS "T4 orphaned workspace removed once older than 300 s + grace" || note FAIL "T4 workspace left: $(ls "$WSROOT")"
[ "$(q "select count(*) from sandbox_events where sandbox_id=$S6 and event_type='sandbox_failed'")" -ge 1 ] && note PASS "T4 sandbox_failed event recorded" || note FAIL "T4 no failure event"

summary
! printf '%s\n' "${RESULTS[@]}" | grep -q '^FAIL'

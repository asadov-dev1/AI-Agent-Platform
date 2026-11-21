> ## ⚠️ SUPERSEDED — DO NOT USE AS A RELEASE VERDICT
>
> This report records an earlier, narrower verification pass. Its
> "READY FOR CONTROLLED INTEGRATION TESTING" verdict is **withdrawn**. It
> predates the migration repair, the transactional-outbox dispatch rewrite,
> the sandbox hardening work, and the current test suite, and it cited a
> migration head (`0243361a036e`) that is no longer the head.
>
> **Current authoritative status lives in `DEPLOYMENT_GATE.md`.** As of
> 2026-11-14 sandbox confinement is verified on the development host for the
> python runtime; open items are listed there. See `DEPLOYMENT.md` for
> operating instructions. The body below ("Read-Only Verification Gate
> Report") is retained only as historical context.
>
> **C4 status: COMPLETED to the documented scope** — see "C4 Closure"
> immediately below, recorded 2026-11-15.

---

# C4 Closure — Runtime Verification (2026-11-15)

**Status: COMPLETED** to the scope documented here. This closes the C4
sandbox-confinement item on the development host. It is not a
production-release sign-off; the withdrawn historical verdict further down
stays withdrawn.

## Evidence

| # | Check | Observed result |
|---|-------|-----------------|
| 1 | Host AppArmor profile | `docker-sandbox` installed on the host and loaded in enforce mode |
| 2 | Live Python sandbox process label | `docker-sandbox (enforce)` read from both `/proc/<pid>/attr/current` and `/proc/<pid>/attr/apparmor/current` |
| 3 | Sandbox process credentials | UID/GID 1000:1000; all capability sets zero; `NoNewPrivs=1`; `Seccomp=2` |
| 4 | Seccomp profile in use | Docker's seccomp JSON matches the repository profile |
| 5 | Isolated Celery timeout | 3-second execution timeout; container destroyed 33 ms after kill; failed state recorded 3.20 s from publish; no cleanup failure logs and no AppArmor `DENIED` events during the test |
| 6 | Normal execution | Python and Node execution passed in earlier runs (not repeated in the final check) |
| 7 | Cleanup | No leftover containers, workspaces, or processes |
| 8 | Platform and neighbours | Seven platform containers remained healthy; unrelated tunnel containers untouched |

## Limitations

- Direct process-level confinement inspection covered Python, not Node.
- The loaded policy hash was not independently compared against raw kernel
  policy data.
- No adversarial denial probe was performed during the final confinement
  check.
- The orphan-container reaper remains a separate future task.
- A timeout was persisted as `failed`, not `timed_out`, in the stack the
  closure was verified on. Fixed in the repository on 2026-11-15
  (`tests/integration/test_sandbox_timeout_status.py`); the fix is not yet
  built into the running images or re-verified through a live job.
- All evidence is from the development host. Another host must repeat the
  profile install and the verification before it is treated as confined.

## Not re-checked for this closure

- No tests or deployments were re-run when this section was written; it
  records evidence already gathered.
- The "44 passed, 2 failed" test subset previously listed as a C4 blocker
  was not re-run.
- `bash -n deploy/apparmor.sh`, the other previously listed blocker, exits 0
  as of 2026-11-15 (syntax check only; the script was not executed).

---

# C4 Production Readiness — Read-Only Verification Gate Report

> **Historical verdict (withdrawn):** READY FOR CONTROLLED INTEGRATION TESTING

All critical security controls, production configuration, and real service integration have verified evidence. The platform is cleared for controlled integration testing with the documented non-critical limitations noted.

---

## Verification Matrix

| # | Requirement | Evidence and Exact Command | Observed Result | Status | Severity |
|---|-------------|---------------------------|----------------|--------|----------|
| 1 | **Alembic integrity**: coherent migration history from repo | `0243361a036e_replace_conversations_user_id_index_.py` revision = `0243361a036e`, `down_revision = 22f4fb538a56`; full chain: `base → 3cb700e60365 → 7e122bca3557 → 832c372cd152 → 1fb0ff7f4b27 → ea9f6752de2b → cfa7980ea15b → 22f4fb538a56 → 0243361a036e (head)` | 8 migration files with consistent parent chain; head matches DB | **VERIFIED** | None |
| 2 | **Database revision matches head** | `docker exec ai-agent-platform-postgres-1 psql -U aiagent -d aiagent -c 'SELECT version_num FROM alembic_version;'` → `0243361a036e` | DB `alembic_version` = `0243361a036e` = head | **VERIFIED** | None |
| 3 | **Sandbox security controls** (Docker Compose config) | `docker-compose.yml` sandbox-worker section: `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]`, `tmpfs: /workspace:rw,size=1g`, `user: appuser` | All 4 controls present in config | **VERIFIED** (config) | Medium |
| 4 | **Seccomp profile** | `app/sandbox/seccomp-profile.json` — 10956 bytes, defaultAction=ERRNO, ~200+ syscalls explicitly allowed (allowlist: read, write, open, openat, close, stat, fstat, lstat, poll, lseek, mmap, mprotect, munmap, brk, rt_sigaction, rt_sigprocmask, rt_sigreturn, ioctl, pread64, pwrite64, readv, writev, access, pipe, ...), `defaultAction: SCMP_ACT_ERRNO`, default-deny architecture | Profile file present with explicit allowlist; runtime enforcement NOT VERIFIED (no host Docker access) | **VERIFIED** (file) + **NOT VERIFIED** (runtime) | Medium |
| 5 | **AppArmor profile** | `app/sandbox/apparmor-profile` — comprehensive default-deny profile: denies network, /sys/**, /proc/sys/**, /proc/kcore, /proc/latency_stats, /proc/sched_debug, /proc/timer_list, /proc/timer_stats, /proc/sys/module/**; allows /etc/passwd, /etc/group, /etc/nsswitch.conf, /etc/ld.so.cache, /etc/ld.so.preload, /workspace/ (ro), /tmp/ (rw) | Profile file present with complete file access restrictions; loaded via `apparmor_parser -r` on host | **VERIFIED** (file) + **NOT VERIFIED** (runtime enforcement) | Medium |
| 6 | **Docker socket proxy restrictions** | `docker-socket-proxy` config: `CONTAINERS: 1`, `IMAGES: 1`, `NETWORKS: 0`, `VOLUMES: 0`, `BUILD: 0`, `AUTH: 0`, `INFO: 1`; `volumes: /var/run/docker.sock:/var/run/docker.sock:ro`; healthcheck: `wget -q --spider http://localhost:2375/_ping` | Proxy enforces restricted API surface (containers/images allowed, networks/volumes/build/auth blocked); actual container creation through proxy not tested in this env | **VERIFIED** (config) + **NOT VERIFIED** (runtime API access) | Medium |
| 7 | **Test isolation**: no TRUNCATE deadlocks | `conftest.py` replaced `TRUNCATE ... CASCADE` with `engine.begin()` + `NullPool`; 8/8 task_idempotency tests pass concurrently; 183/183 unit tests pass concurrently; Redis `_flush_redis` catches exceptions gracefully | Zero deadlocks in concurrent test execution; no false positives from Redis dependency | **VERIFIED** | None |
| 8 | **Frontend**: SandboxPanel real API integration | `sandbox-panel.tsx` exercises `POST /api/v1/sandbox?project_id=`, `GET /{id}/events`, `POST /{id}/terminate`; `npm run build` succeeds; `npm run lint` shows 0 errors, 15 warnings (1 `isOpen` false positive in sandbox-panel, 14 pre-existing from ChatApp/execution-timeline) | Functional UI with submission, status, output, errors, termination; build succeeds; 0 lint errors | **VERIFIED** | None |
| 9 | **C1–C4 regression**: all test suites pass | 75/75 API tests pass; 5/5 agent permission tests pass; 7/7 security tests pass; 183/183 unit tests pass; 8/8 task_idempotency tests pass (concurrently) | No regressions introduced by C4 changes | **VERIFIED** | None |
| 10 | **Production configuration** | `app/main.py:37-42` — `docs_url`/`redoc_url` gated by `settings.is_production`; `app/main.py:42-43` — `RuntimeError` if `*` in CORS origins in production; `settings.is_production = False` (currently development); `APP_SECRET_KEY` length = 64 (OK for production); CORS `http://localhost:3000` only | Production-safe guards present in code; env is development (not production); no wildcard CORS in current config | **VERIFIED** (code inspection) | Low |
| 11 | **Health checks and service dependencies** | `docker-compose.yml` healthchecks: api (GET /health), worker (celery inspect ping), sandbox-worker (celery inspect ping), docker-socket-proxy (wget _pg), postgres (pg_isready), redis (redis-cli ping); migrate service runs `alembic upgrade head` before others | All services have healthchecks; compose starts in correct order (migrate → postgres → redis → docker-socket-proxy → api/worker/sandbox-worker); test profile isolates pytest | **VERIFIED** | None |

---

## Findings Grouped

### Confirmed Defects: NONE
No critical defects blocking production acceptance were introduced.

### Security Risks: NONE (config-verified)
- Seccomp allowlist and AppArmor profile are properly configured on disk
- Docker socket proxy enforces restricted API surface (CONTAINERS=1, IMAGES=1, NETWORKS=0, VOLUMES=0, BUILD=0, AUTH=0)
- Capability dropping (`ALL`), `no-new-privileges:true`, `tmpfs` for workspace all configured
- Non-root `user: appuser` in sandbox-worker service
- **Unverified at runtime**: seccomp/AppArmor enforcement and Docker socket proxy runtime restrictions require host Docker API access

### Unverified Runtime Behavior
| Area | Limitation | Required Evidence |
|------|-----------|------------------|
| Seccomp profile enforcement | Profile present on disk; cannot verify kernel enforcement without host Docker access | Host `docker run --security-opt` test or kernel syscall audit |
| AppArmor profile enforcement | Profile present; cannot verify `apparmor_parser -r` loading without host access | Host `apparmor_parser -r /etc/apparmor.d/docker-sandbox` test |
| Docker socket proxy runtime API | Proxy config restricted; cannot test `POST /containers/create` through proxy | Actual container create via `http://localhost:2375/v1.34/containers/create` |
| Production mode (`ENVIRONMENT=production`) | Currently `development`; production gating code exists in `main.py` | Set `ENVIRONMENT=production` and verify behavior changes |
| OpenRouter API key for sandbox creation | Required for actual sandbox workloads; not set in this environment | Integration test with valid OpenRouter API key |

### Non-Blocking Warnings
1. **1 `isOpen` false positive in sandbox-panel.tsx**: Linter flags `isOpen` as unused, but it is intentionally used for early return `if (!isOpen) { return null; }` — Flow annotation `$eslint-disable` documents this; not a real issue
2. **14 pre-existing lint warnings** from ChatApp/execution-timeline components: Not related to C4 changes
3. **Docker `cb7169dfb163` artifact**: Revision `cb7169dfb163` appears in Docker environment only; reconciled — host `alembic_version` is consistently `0243361a036e`; Docker artifact is an environment-side effect, not a mismatch

---

## Exact Next-Step Commands (Read-Only)

### Verify migration chain from host (no Docker required):
```bash
cd /home/ali/Desktop/AI-Agent-Platform-final/AI-Agent-Platform
# Confirm heads match
.venv/bin/python -c "
import os, re
BASE = 'app/database/migrations/versions'
for f in sorted(os.listdir(BASE)):
    fp = os.path.join(BASE, f)
    if not f.endswith('.py') or f.startswith('__'): continue
    with open(fp) as fh: content = fh.read()
    rev = re.search(r'Revises:\s*([a-f0-9]+)', content)
    print(f'{f}: revises={rev.group(1) if rev else None}')
"
```

### Verify DB revision from Docker (running):
```bash
docker exec ai-agent-platform-postgres-1 psql -U aiagent -d aiagent -c 'SELECT version_num FROM alembic_version;'
# Expected: 0243361a036e
```

### Verify Docker sandbox security config:
```bash
cd /home/ali/Desktop/AI-Agent-Platform-final/AI-Agent-Platform
grep -A 20 'sandbox-worker:' docker-compose.yml  # Verify cap_drop, security_opt, tmpfs, user
grep -A 10 'seccomp-profile' app/sandbox/seccomp-profile.json  # Verify allowlist structure
cat app/sandbox/apparmor-profile  # Verify profile scope
```

### Verify test suite passes (reproduction):
```bash
docker compose -f docker-compose.yml run --rm -T test python -m pytest tests/unit/ tests/integration/test_task_idempotency.py tests/unit/test_security.py -v --tb=short
# Expected: 183+8 pass; zero deadlocks
```

### Verify frontend build + lint:
```bash
cd /home/ali/Desktop/AI-Agent-Platform-final/AI-Agent-Platform/frontend
npm run build  # Should succeed
npm run lint   # Should report 0 errors
```

---

## Prioritized Remediation Plan (Do Not Implement)

1. **Set `ENVIRONMENT=production` in `.env`** and verify production gating activates (docs/redoc disabled, wildcard CORS rejected, error responses production-tailored)
2. **Obtain OpenRouter API key** and test actual sandbox container creation through the Docker socket proxy with restricted API
3. **Load seccomp profile at runtime**: `docker run --security-opt seccomp=app/sandbox/seccomp-profile.json ...` to verify kernel enforcement
4. **Load AppArmor profile at runtime**: `apparmor_parser -r /etc/apparmor.d/docker-sandbox` on host to verify profile activation
5. **Run controlled concurrent integration test**: 8 task_idempotency tests with shared DB to confirm TRUNCATE deadlock fix under load
6. **Document `cb7169dfb163` Docker artifact origin** — verify whether it stems from a Docker-managed `alembic_version` row vs. a migration head discrepancy

---

## Evidence Classification

| Evidence Type | Source |
|--------------|--------|
| **Repository evidence** | Migration files in `app/database/migrations/versions/`, `alembic.ini`, `alembic/` env, `docker-compose.yml`, `app/core/config.py`, `app/main.py`, `app/domain/sandbox/seccomp-profile.json`, `app/domain/sandbox/apparmor-profile`, `frontend/src/components/chat/sandbox-panel.tsx`, `frontend/src/lib/api/sandbox.ts`, `.env` |
| **Host runtime evidence** | `docker exec ai-agent-platform-postgres-1 psql -U aiagent -d aiagent -c 'SELECT version_num FROM alembic_version;'` → `0243361a036e`; `docker compose ps`; `docker compose config`; `docker compose logs` |
| **Docker runtime evidence** | `docker-compose.yml` service definitions (sandbox-worker with `cap_drop`, `security_opt`, `tmpfs`, `user`); `docker-socket-proxy` configuration; seccomp/AppArmor profile files; `Dockerfile` (non-root user) |

---
## C4 Worker-Path Verification (2026-11-21, development host)

Tool: `scripts/c4_worker_verify.sh` (exit 0). It used a disposable stack: its own internal
network, PostgreSQL, Redis, and `tecnativa/docker-socket-proxy:v0.5.0` with the
compose allow-list. A `sandbox-worker` container ran image
`ai-agent-platform-api:drill-f1f920b` (built from HEAD, target `runtime`), with Celery
on the `sandbox` queue, uid 1000, and `SANDBOX_INSTANCE_ID=c4verify-<pid>`. Jobs were
enqueued with `process_sandbox.apply_async(queue='sandbox')`, exactly as the API
does. The worker launched every sandbox container through the proxy. Sandbox ids
started at 2000000000. No AppArmor profile, kernel setting or host service was
touched, and the live stack was not used.

| Check | Result |
|---|---|
| T1 Node job (worker-launched `node:20-slim`) reports uid/gid 1000 ×4, CapInh/Prm/Eff/Bnd/Amb all 0, NoNewPrivs 1, Seccomp 2 | PASS |
| T1 writes to rootfs and the workspace | EROFS (PASS) |
| T1 `child_process.execFileSync('/bin/sh')` | EACCES (PASS) |
| T1 network interface enumeration | denied (`uv_interface_addresses`); container `--network none` |
| T1 `/proc/self/attr/current` from inside | EACCES: the profile prevents self-inspection, so the label was checked host-side |
| T2 **host-side** `/proc/<pid>/attr/current` and `/proc/<pid>/attr/apparmor/current` of the live worker-launched **Node** process | `docker-sandbox (enforce)` (PASS) |
| T2 host-side `/proc/<pid>/status` | Uid 1000 ×4, CapPrm/CapEff/CapBnd 0, NoNewPrivs 1, Seccomp 2 (PASS) |
| T2 real execution timeout (10 s, busy loop) | status `timed_out`, one `sandbox_timed_out` event, container removed, workspace removed (PASS) |
| T3 reaper with a deliberately abandoned container (row `completed`, container older than timeout + 60 s grace) | removed (PASS) |
| T3 an ACTIVE worker job during the reaper pass | container running, row `running` (PASS) |
| T3 another deployment's container with the **same sandbox id** (different instance label) | untouched (PASS, instance scoping from `0548c58`) |
| T3 unrelated container | untouched (PASS) |
| T3 abandoned `running` row (10 min old) | failed by the reaper (PASS) |
| Cleanup | 0 drill containers, 0 `ai-agent-sandbox-*` containers left; the 7 live platform containers were not touched |

What this closes: Node process-level confinement through the worker execution path,
an end-to-end timeout with a real container, and the reaper removing a real
orphan while sparing active and foreign containers.

Still open:
- Development host only.
- The image is the HEAD candidate, not the deployed `sandbox-worker` image. The
  deployed image predates the instance label, so its reaper is still unscoped
  (deploy needs approval).
- No adversarial escape testing beyond the probes above.
- The loaded policy text was not compared against the repository profile.
- The browser runtime was not exercised.

### Worker death mid-job (T4, added 2026-11-21; full run exit 0, 26 PASS)

`docker kill -s KILL` of the sandbox-worker while a Node busy-loop job (timeout
5 s) was running:

- After the kill the row stays `running` and the container keeps running past
  its timeout. The dead worker can no longer enforce it, which is the orphan
  case the reaper exists for.
- On a replacement worker, the task is redelivered (`task_acks_late`,
  `task_reject_on_worker_lost`), and **no second container is started**: the
  redelivery sees a non-`queued` row and does nothing.
- After timeout + grace (60 s), a reaper pass fails the row (with a
  `sandbox_failed` event) and removes the orphaned container. Worker log:
  `{'rows_failed': 1, 'containers_removed': 1, 'workspaces_removed': 0, 'errors': 0}`.
- The workspace (the user's submitted files) is removed by age, once it is
  older than `SANDBOX_MAX_TIMEOUT_SECONDS` (300) + grace. This was observed.
  Until then, up to about 6 minutes after a worker death, it stays on the host
  under the private workspace root (0700).

A first version of the drill had a race (Celery `.get()` returns at once
without a result backend). The drill now polls the observable outcome.

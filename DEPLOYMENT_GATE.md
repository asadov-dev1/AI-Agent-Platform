# AI-Agent-Platform — C4 Production Deployment Gate

> **Current release status: `RELEASE_READINESS_REPORT.md` (2026-11-21) — NOT
> production-ready; prioritised blockers listed there.** This file is kept as the
> C4 gate history.

Last evidence refresh: 2026-11-14 (§3, §4, §5). C4 status wording in the
verdict and §7 aligned on 2026-11-15 with the closure recorded in
`C4_PRODUCTION_READINESS_REPORT.md` ("C4 Closure") and `CLAUDE.md` §17; no
tests or deployments were run for that alignment. §1 and §2 record
the 2026-10-27 remediation cycle and are kept as history; where they disagree
with §3/§5 (test counts, migration head), §3/§5 are current. Nothing in this
document authorises a production database operation.

## Verdict

**C4 SANDBOX CONFINEMENT: COMPLETED to the documented scope on the
development host — closure recorded 2026-11-15. This is not a
production-release sign-off.**

The previous BLOCKED status is withdrawn. The `docker-sandbox` profile is
loaded in enforce mode, and a sandbox job submitted through the normal API
(`POST /api/v1/sandbox`) ran to completion under it, wrote and read its
scratch files, and was denied every prohibited operation probed (§3.1,
2026-11-14). The closure evidence and its limitations are summarised in §7;
the full record is `C4_PRODUCTION_READINESS_REPORT.md`, section "C4 Closure".
This is evidence for the development host only. Open items are listed in §5,
§6 and §7; in particular, no production database migration has been
rehearsed.

---

## 1. What changed in this remediation cycle

### 1.1 Migration integrity

The repository previously could not build its own schema: three revisions
existed only as orphaned bytecode, and a later revision pointed at a parent
that was absent from the tree.

| Revision | Role after repair |
|---|---|
| `23050e5a2dcb` | Restored: executions + execution_events |
| `87d7b7836dcd` | Restored: workspaces + projects |
| `04bbce1cafd7` | Restored: canonical creator of `sandboxes` / `sandbox_events` |
| `cb7169dfb163` | Retained as a documented compatibility **no-op**; its DDL duplicated `04bbce1cafd7` and could never have applied after it |
| `8a7b3c2d1e5f` | Reparented to `cb7169dfb163`; constraint/index conversion and downgrade corrected |
| `b7c41e9a2d63` | New head: outbox delivery tracking (`attempts`, `last_error`, status index) |

Single head: **`b7c41e9a2d63`**.

Restored revisions were reconstructed from verified disassembly of the orphan
bytecode plus the ORM definitions; no bytecode was executed.

### 1.2 Chat-to-worker dispatch

Dispatch previously had two paths (a direct `send_task` from the sandbox
route and outbox processing), so a broker failure could leave work pending
with no durable record. The transactional outbox is now the **only** dispatch
path:

- `docker-compose.yml` gains a dedicated `beat` service.
- `app/workers/celery_app.py` schedules `dispatch-outbox` every
  `OUTBOX_POLL_INTERVAL_SECONDS` (default 2.0) on the `chat` queue.
- `_process_outbox_async` validates the payload, atomically claims the row
  (`pending → delivering`, incrementing `attempts`), publishes, then records
  `delivered` or returns the row to `pending` with `last_error`.
- Broker/network failures retry indefinitely. Invalid or unsupported work is
  terminal: the row becomes `failed`, and the target message/execution/sandbox
  is failed so user-visible work cannot stay pending forever.
- Delivery is at-least-once (publish succeeds, commit fails ⇒ republish); the
  worker's status guard makes the duplicate harmless.

### 1.3 Sandbox hardening

`app/workers/tasks.py` now launches sandboxes with:

`--init`, non-root uid/gid 1000, `--read-only`, `--cap-drop ALL`,
`no-new-privileges`, seccomp and AppArmor `--security-opt`, `--network none`,
memory + `--memory-swap` equal (no swap fallback), PID limit, `core=0:0` and
`nofile` ulimits, a `noexec,nosuid,nodev` scratch tmpfs at `/tmp` owned by
uid/gid 1000 with mode `0700`, `--stop-timeout 1`,
`--log-driver none`, and `--mount` (fails closed when the source is absent)
instead of `-v`.

Also enforced in code:

- Workspace root is configurable (`SANDBOX_WORKSPACE_ROOT`) and must be an
  absolute path; workspace paths are validated against traversal/NUL/absolute
  escapes, created `0700`, and cleaned up on success, error, timeout, and
  cancellation.
- The seccomp profile must exist before Docker is invoked; absence is a hard
  failure, never a silent fall-through to Docker's permissive default.
- Container removal runs on timeout and `CancelledError`.
- Docker arguments echoed to logs are redacted.
- Request schema rejects path traversal, NUL bytes, absolute paths, oversized
  file maps, and invalid environment-variable names.

`app/sandbox/seccomp-profile.json` is a two-rule profile: default
`SCMP_ACT_ERRNO`, 65 explicit deny names, 183 sorted/deduplicated allow names.

`app/sandbox/apparmor-profile` now uses explicit **deny** rules:
`deny capability,`, `deny network,`, `deny ptrace,`, `/proc/*/mem`,
`/proc/*/map_files/**`, `/sys/**`, `/proc/sys/**`, `/dev/**`, and the usual
kernel-info files. (A bare `capability,` or `network,` rule would *allow*, not
deny; the earlier profile was wrong on this point and was corrected.)

### 1.4 Compose and production configuration

- `docker-socket-proxy` pinned to `tecnativa/docker-socket-proxy:v0.5.0`;
  `read_only`, `cap_drop: ALL`, `no-new-privileges`, writable `/tmp` tmpfs,
  and reachable only on the internal `sandbox_control` network.
  `CONTAINERS`/`IMAGES`/`POST` remain enabled because `docker run` needs
  create+start and the proxy has no narrower switch. `EXEC`, volumes,
  networks, build, auth, commit, configs, swarm, secrets, services and session
  APIs are explicitly denied. `EXEC=0` blocks `/exec/{id}/start`.
- `sandbox-worker` alone joins `default` + `sandbox_control` and mounts the
  workspace at the identical absolute path (the Docker daemon resolves
  bind-mount sources on the host, not inside the worker).
- `migrate`, `api`, `worker`, `beat`, `sandbox-worker` all run
  `read_only: true`, `cap_drop: ALL`, `no-new-privileges:true`, with a
  writable `/tmp` tmpfs.
- `ENVIRONMENT` is mandatory in Compose interpolation; omitting it fails
  config generation instead of silently running production in development.
- `.env.example` documents `TRUSTED_HOSTS`, `PROXY_TRUSTED_IPS`, all rate
  limits, outbox settings, and the sandbox workspace/profile prerequisites.

### 1.5 Test-harness isolation

`tests/conftest.py` previously committed fixture rows through
`engine.begin()`, leaking data between tests. It now holds an explicit
connection transaction and rolls it back. Production code paths that open
their own session (Celery-style `new_worker_session_context`, the SSE route's
`get_session_factory`) cannot see uncommitted rows, so two additional
fixtures commit through the real engine and truncate every application table
before and after each test:

- `independent_session`
- `independent_session_client`

Ordinary tests stay on rollback-only `db_session`.

---

## 2. Verification evidence

### 2.1 Python test suite

Command (against a disposable PostgreSQL 18 cluster and Redis, never a
project or production database):

```bash
python -m pytest tests/ -q -p no:cacheprovider
```

| Run | Result |
|---|---|
| 1 | `407 passed` (398 core + 9 port-allocation) |
| 2 | `407 passed` (398 core + 9 port-allocation) |

Breakdown: unit 279 (including port-allocation), integration 23, api 75,
security 30.

Residual-row check immediately after both runs:

```
0 users, 0 messages, 0 metrics, 0 outbox, 0 sandboxes, 0 refresh_tokens
```

### 2.2 Focused regression suites

```bash
python -m pytest \
  tests/unit/test_outbox_dispatch.py \
  tests/integration/test_outbox_dispatch.py \
  tests/unit/test_sandbox_hardening.py \
  tests/unit/test_apparmor_profile.py \
  tests/unit/test_apparmor_deployment.py \
  tests/unit/test_apparmor_rollback.py \
  migration_tests/ -q
```

Result: **97 passed**.

### 2.3 Migration verification

`migration_tests/` (kept outside `tests/` so it does not load the application
database fixture): **6 passed** — static graph, single-head, chain order, and
ORM/schema coverage checks.

Against the disposable PostgreSQL 18 cluster:

| Check | Result |
|---|---|
| `alembic upgrade head` from empty | passes |
| ORM vs. migrated schema comparison | matches |
| `alembic downgrade base` | passes |
| re-`upgrade head` | passes |
| `alembic current` | `b7c41e9a2d63 (head)` |
| `alembic check` | `No new upgrade operations detected.` |

### 2.4 Compose validation

```bash
ENVIRONMENT=production TRUSTED_HOSTS=localhost \
  docker compose -f docker-compose.yml config --quiet
# exit 0

env -u ENVIRONMENT docker compose -f docker-compose.yml config --quiet
# exit 1: required variable ENVIRONMENT is missing a value
```

### 2.5 Port allocation (project-scoped)

Port 8000 is occupied on this host by another project and was left untouched.
Compose publishes the API on `${API_HOST_PORT}:8000` (default `8001`), keeping
the internal container port at 8000:

```bash
API_HOST_PORT=8001 docker compose -f docker-compose.yml config --quiet
# exit 0; rendered api ports: target 8000, published 8001
```

The rendered mapping confirms `target: 8000`, `published: "8001"`, and
`API_HOST_PORT: "8001"` is passed into the app container. The container-local
health check still targets `http://localhost:8000/health` (inside the
container), while the host-facing URL uses the published port.

`app/core/ports.py` implements the selection policy:
respect a valid available `API_HOST_PORT`, otherwise default `8001`, and fail
clearly (without touching the occupying process) when the configured port is
occupied.

```bash
.venv/bin/python -m pytest tests/unit/test_port_allocation.py -q
# 9 passed
```

**Host-port checking scope:** `allocate_api_host_port()` probes `127.0.0.1` from
whichever process runs it. For native runs that is the real host, so an
occupied host port is caught before uvicorn binds. Inside the API Docker
container the same probe checks the container's `127.0.0.1`, not the host; a
host-port conflict under Docker is therefore surfaced by Docker's bind error
when publishing `${API_HOST_PORT}:8000`, not by the in-container probe. In
both cases the result is a clear failure — the port is never silently taken
over and the occupying project is never disturbed.

### 2.6 AppArmor static check

```bash
apparmor_parser -Q -K app/sandbox/apparmor-profile
```

Passes. `-Q` parses without loading and `-K` avoids writing the root-owned
cache. This is a syntax check only.

### 2.7 Frontend

| Check | Result |
|---|---|
| `npm test` (Vitest) | 13 passed |
| `npm run build` | succeeds |
| `npm run lint` | 0 errors, 15 pre-existing warnings |

---

## 3. Evidence levels for sandbox confinement

| Level | Status | Establishes |
|---|---|---|
| Static parser check of the AppArmor profile | PASS | Profile syntax is valid |
| Unit tests over profile text, Docker args, Compose wiring, schema bounds | PASS | Repository is wired to fail closed and to request confinement |
| Host profile loaded (`/sys/kernel/security/apparmor/policy/profiles/docker-sandbox.*/mode` = `enforce`; host view of the container processes reports `docker-sandbox (enforce)`) | VERIFIED 2026-11-14 | Loaded at boot by `apparmor.service` from `/etc/apparmor.d/docker-sandbox`, byte-identical to `app/sandbox/apparmor-profile` |
| Real sandbox execution confined by the loaded profile | VERIFIED 2026-11-14 | Container built by `_build_docker_run_args` via the socket proxy: Docker reports `AppArmorProfile=docker-sandbox`; `/sys`, `/proc/sys`, `/dev/urandom`, exec of `/bin/sh` denied (allowed in a `docker-default` control run); compute, `/etc/passwd`, workspace read allowed; exit 0. A nonexistent profile name fails container creation (no silent fallback) |
| Tightened seccomp allowlist compatible with the runtime command | VERIFIED 2026-11-14 (python and node) | `python:3.12-slim` and `node:20-slim` (v20.20.2) ran to exit 0 with `Seccomp: 2` |
| Real job through the application API | VERIFIED 2026-11-14 | See §3.1 |
| Read-only application containers actually start | VERIFIED 2026-11-14 | `api`, `worker`, `beat`, `sandbox-worker`, `docker-socket-proxy` running with `ReadonlyRootfs=true`, `CapDrop=[ALL]`, `no-new-privileges:true`; health checks healthy; `GET /ready` → 200 |

### 3.1 Real API sandbox job (2026-11-14)

A newly registered user created a workspace and project, then submitted a
python job with one input file via `POST /api/v1/sandbox?project_id=…`
(sandbox id 4). Result: `202` accepted → `completed`, `exit_code 0`, events
`sandbox_queued → sandbox_starting → sandbox_started → sandbox_completed`.

Observed from the host while the container was running:

- `AppArmorProfile=docker-sandbox`; `/proc/<pid>/attr/current` of both
  container processes = `docker-sandbox (enforce)`; `Uid 1000`,
  `CapEff 0000000000000000`, `NoNewPrivs 1`, `Seccomp 2`.
- `ReadonlyRootfs=true`, `CapDrop=[ALL]`, `NetworkMode=none`, not privileged,
  memory = memory-swap = 256 MiB, 1 CPU, `PidsLimit=64`, `core=0`,
  `nofile=1024`.
- Tmpfs `/tmp: rw,nosuid,nodev,noexec,size=2097152,uid=1000,gid=1000,mode=0700`;
  bind mount of the per-job workspace at `/workspace/src`, read-only.

Reported by the job itself:

- Allowed: read `/workspace/src/input.txt`; write and read back
  `/tmp/out.txt` (`/tmp` is `1000:1000 0700`).
- Denied: write to `/workspace`, `/workspace/src`, `/` and `/etc` (read-only
  file system); outbound socket; read of `/proc/self/attr/current`, `/sys`
  and `/etc/shadow`; `setuid(0)`; `mount`; exec of a script from `/tmp`
  (`noexec`); exec of `/bin/sh`.

Workspace lifecycle: `/var/lib/ai-agent-sandbox/workspaces` is `1000:1000
0700`; during the run it held `sandbox_4_*` (`1000:1000 0700`) with
`input.txt` (`0600`); after completion the directory was empty and no
sandbox container remained.

**Scratch-space defect found and fixed in this pass.** The launcher mounted
its scratch tmpfs at `/workspace`. That was unwritable for two independent
reasons: the tmpfs was `root:root 0755` while the process runs as uid 1000,
and the enforced profile grants `/workspace/** r` only (kernel audit:
`apparmor="DENIED" operation="mknod" profile="docker-sandbox"
name="/workspace/out.txt"`), so correcting ownership alone did not help. The
profile already grants `/tmp/** rw`, so the scratch tmpfs now mounts at
`/tmp` with `uid=1000,gid=1000,mode=0700`. The host profile was not changed
or reloaded, and no other control was relaxed.

Unit tests never execute `deploy/apparmor.sh`, never touch `/etc` or systemd,
and cannot establish kernel enforcement.

---

## 4. Host-side procedure (for a new host)

**Status on this host: steps 1–5 done and verified 2026-11-14 (§3).** The
profile was already installed in `/etc/apparmor.d` and loaded at boot by
`apparmor.service`; step 3 was run by the operator. On any other host these
steps require explicit authorization and host root.

1. Install and load the profile:
   ```bash
   sudo ./deploy/apparmor.sh --install-service
   ```
   The script validates with `apparmor_parser -Q -K`, backs up an existing
   profile (mode 0600) to `/var/backups/ai-agent-platform/apparmor/` — never
   inside `/etc/apparmor.d`, where a backup would be loaded as a duplicate
   `docker-sandbox` definition — installs to
   `/etc/apparmor.d/docker-sandbox`, loads it, verifies `(enforce)` status,
   and restores the on-disk profile, kernel state and unit enablement on
   failure.

   `--install-service` is optional: `apparmor.service` already loads every
   profile in `/etc/apparmor.d` at boot. On a host where
   `apparmor-docker-sandbox.service` has never been installed (systemd
   reports `not-found`, exit 4, and no unit file exists) the option now
   proceeds, and a failed install rolls back to `not-found` (fixed in the
   repository 2026-11-15; covered by `tests/unit/test_apparmor_rollback.py`
   with stubbed `systemctl` only — the script has not been executed on a
   fresh host). A systemd that prints nothing for a missing unit still
   aborts before any change; run the script without the option there.
2. Confirm `docker-sandbox (enforce)` appears in
   `/sys/kernel/security/apparmor/profiles`.
3. Create the host workspace directory and make it writable by uid/gid 1000:
   ```bash
   sudo install -d -o 1000 -g 1000 -m 0700 \
     /var/lib/ai-agent-sandbox/workspaces
   ```
4. Launch one real sandbox and prove the profile actually denies a forbidden
   action (for example, a network connect or a `/sys` read) rather than
   merely being present.
5. Exercise `docker compose up --build` and verify the read-only application
   containers and the pinned socket proxy start and operate correctly.

Without step 1–2, sandbox creation fails closed with:

```
AppArmor profile 'docker-sandbox' not found or not loaded on host.
Load with: apparmor_parser -r /etc/apparmor.d/docker-sandbox
```

---

## 5. Deployment checklist

| Item | Status | Notes |
|---|---|---|
| Migration chain coherent, single head `a9c1e7d4b2f6` | PASS | Static + real PostgreSQL upgrade/downgrade/`check`; running stack reports `a9c1e7d4b2f6 (head)` |
| `alembic check` clean | PASS | No pending model/schema drift |
| Outbox is the only dispatch path | PASS | Beat + atomic claim + retry/terminal states |
| Seccomp profile present and fail-closed | PASS | 65 deny / 183 allow, default `ERRNO` |
| AppArmor profile syntax | PASS | `apparmor_parser -Q -K` |
| Compose config validates | PASS | Missing `ENVIRONMENT` fails; `${API_HOST_PORT}:8000` renders |
| App containers hardened | PASS (config) | read-only, `cap_drop: ALL`, `no-new-privileges` |
| Project-scoped API host port | PASS | Default `8001` (8000 occupied by another project); invalid/occupied port fails clearly, never takes over another project |
| Full Python suite + migration tests | PASS | `pytest tests migration_tests -q`: 590 passed, exit 0 (2026-11-14, isolated `aiagent_test` database and Redis indexes 14/15) |
| Frontend tests / build / lint | PASS | 13 passed / build OK / 0 errors |
| AppArmor loaded on host | VERIFIED 2026-11-14 | `docker-sandbox` in enforce mode; see §3 |
| Real sandbox confinement proven | VERIFIED 2026-11-14 | See §3 |
| Host workspace directory | VERIFIED 2026-11-14 | `/var/lib/ai-agent-sandbox/workspaces` is `1000:1000 0700`; worker write probe succeeds |
| Real API sandbox job | VERIFIED 2026-11-14 | See §3.1 (python runtime) |
| Real `docker compose up` verified | VERIFIED 2026-11-14 | Stack running and healthy with read-only, capability-dropped containers; see §3 |
| `node` sandbox runtime | VERIFIED 2026-11-14 (development host, launched from the host; not yet through the redeployed `sandbox-worker`/socket proxy or the API) | `tests/integration/test_sandbox_node_runtime.py`, 7 passed: real `node:20-slim` containers via `_run_sandbox_in_container` with the repository seccomp profile and the loaded `docker-sandbox` profile; uid/gid 1000, `/tmp` scratch read/write, workspace read-only, rootfs `EROFS`, `/sys` + `/proc/sys` + `/bin/sh` exec denied, no sockets, `CapEff=0`, timeout removes the container. Requires `--entrypoint /usr/local/bin/node`: the image's `docker-entrypoint.sh` is refused by the profile. Known limit: listing `/tmp` itself is `EACCES` (both runtimes) |
| Production DB migration rehearsed | **OPEN** | No production backup exists. Development-host backup drill done 2026-11-21 (restore, `a0b4c3d5e6f7`→head, downgrade cycle, failure modes): `docs/DATABASE_RECOVERY_RUNBOOK.md` §8 |

---

## 6. Residual risks

- The tightened seccomp allowlist and the AppArmor profile (which denies
  `/dev/**`) have run a real container for the python runtime only. The node
  runtime may need rules that have not been exercised; a launch failure there
  would be a compatibility bug, not a security relaxation.
- The enforced profile does not permit exec of `/bin/sh`, so sandboxed code
  cannot spawn shell subprocesses. This is intended, but user programs that
  rely on a shell will fail.
- The scratch tmpfs is sized at twice `max_output_bytes` (minimum 1 MiB,
  maximum 100 MiB) and counts against the container memory limit.
- `8a7b3c2d1e5f` is reparented. A legacy database stamped at that revision
  without the restored ancestors cannot be fully proved correct from this
  repository alone. Back up, run `alembic check`, and prefer upgrade over
  downgrade. Its downgrade restores `outbox.message_id NOT NULL`, so drain
  sandbox-only outbox rows first.
- `_process_outbox_async` is at-least-once by design.
- No load test against real provider rate limits, no multi-replica test, and
  no production-database rehearsal has been performed.

---

## 7. Gate decision

**C4 sandbox confinement: COMPLETED to the documented scope on the
development host (closure recorded 2026-11-15).** The previous BLOCKED status
is withdrawn. This decision is not a production-release sign-off.

Evidence the closure rests on (full record:
`C4_PRODUCTION_READINESS_REPORT.md`, section "C4 Closure"):

- Host `docker-sandbox` profile installed and loaded in enforce mode.
- Live Python sandbox process labelled `docker-sandbox (enforce)` in both
  `/proc/<pid>/attr/current` and `/proc/<pid>/attr/apparmor/current`.
- Sandbox process UID/GID 1000:1000, all capability sets zero,
  `NoNewPrivs=1`, `Seccomp=2`.
- Docker's seccomp JSON matches the repository profile.
- Isolated Celery timeout: 3-second execution timeout, container destroyed
  33 ms after kill, failed state recorded 3.20 s from publish, no cleanup
  failure logs and no AppArmor `DENIED` events during the test.
- Normal Python and Node execution passed in earlier runs (not repeated in
  the final check).
- Cleanup verified: no leftover containers, workspaces, or processes.
- Seven platform containers stayed healthy; unrelated tunnel containers were
  not touched.

Limitations — the C4 claim does not extend beyond these:

- Direct process-level confinement inspection covered Python, not Node.
- The loaded policy hash was not independently compared against raw kernel
  policy data.
- No adversarial denial probe was performed during the final confinement
  check; the denials in §3.1 are from the 2026-11-14 API job.
- The orphan-container reaper is a separate future task and is outside this
  closure.
- A timeout was persisted as `failed`, not `timed_out`, in the stack the
  closure was verified on. Fixed in the repository on 2026-11-15
  (`tests/integration/test_sandbox_timeout_status.py`); the fix is not yet
  built into the running images or re-verified through a live job.
- Verified on the development host only. Any other host must repeat §4 and
  reproduce §3.1 before it is treated as confined.

Earlier blockers:

- Profile not proven loaded in enforce mode: resolved (above).
- Runtime confinement not verified: resolved to the scope above.
- `bash -n deploy/apparmor.sh`: exits 0 as of 2026-11-15 (syntax check only;
  the script was not executed).
- The "44 passed, 2 failed" test subset was **not re-run** as part of the
  closure. It is not resolved by this decision and must not be cited as
  passing without running it.

Not covered by this decision: a production-release sign-off, a production
database migration rehearsal (§5, OPEN), and the residual risks in §6.
Completion does not relax the host rules: host AppArmor must not be modified,
reloaded, or restarted, and the profile must not be installed or replaced,
without explicit approval.

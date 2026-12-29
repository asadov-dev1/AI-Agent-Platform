# AI-Agent-Platform — Deployment & Operations

Accurate as of the last repository verification (2026-10-27). See
`ARCHITECTURE.md` for design rationale and `DEPLOYMENT_GATE.md` for the
current release-gate verdict.

## 1. Prerequisites

- Python 3.12 (native development; the container image uses `python:3.12-slim`)
- PostgreSQL 16 or newer (the migration suite was verified against PostgreSQL 18)
- Redis 7
- An OpenRouter API key, or any OpenAI-compatible endpoint via `OPENROUTER_BASE_URL`
- For container deployment: Docker Engine with Compose v2
- For sandbox execution: a host directory writable by uid/gid 1000, the
  repository seccomp profile, and a host-loaded AppArmor profile (see §8)

## 2. Port configuration

AI-Agent-Platform must coexist with other projects on the same machine. Host
published ports are configurable and project specific; internal container
ports stay on stable service names (the API container always binds port 8000
internally, and services talk to each other over Docker service names such as
`postgres:5432` and `redis:6379`).

### API host port (`API_HOST_PORT`)

The API is published to the host on `${API_HOST_PORT}:8000`. The default is
`8001`, because port 8000 is frequently occupied by neighbouring projects.

```bash
# .env (development example)
API_HOST_PORT=8001
TRUSTED_HOSTS=localhost,127.0.0.1   # hostnames only, WITHOUT ports
CORS_ALLOWED_ORIGINS=http://localhost:3001
```

`TRUSTED_HOSTS` entries must be bare hostnames/IPs (no `:port`): Starlette's
TrustedHostMiddleware compares the parsed host only, so `localhost:8001` in
that list causes every request to be rejected. The live loopback deployment uses
`TRUSTED_HOSTS=localhost,127.0.0.1` and `CORS_ALLOWED_ORIGINS=http://localhost:3001`.

If another project occupies 8001, leave that project completely untouched and
set `API_HOST_PORT` to any free port in the documented range `8001-8010`.
Whenever you change the host port, update `CORS_ALLOWED_ORIGINS`,
`TRUSTED_HOSTS` and `NEXT_PUBLIC_API_URL` to match the new public URL, and
restart the API.

Startup validation:
- `API_HOST_PORT` must be an integer in `1-65535`; otherwise the API refuses
  to start with a clear error.
- If the configured port is already occupied, the API refuses to start and
  names an available alternative; it never silently binds elsewhere and never
  stops or reconfigures the occupying process.

**Native vs Docker port checking:** For native runs, `allocate_api_host_port()`
probes the real host `127.0.0.1`, so an occupied host port is caught before
uvicorn binds. Under Docker, the API container's own socket probe checks the
container's `127.0.0.1`, not the host; host-port conflicts under Docker are
surfaced by Docker's bind error when publishing `${API_HOST_PORT}:8000`. In
both cases the result is a clear failure — the port is never silently taken
over and the occupying project is never disturbed.

### PostgreSQL and Redis

Both remain private to the project by default and are **not** published to the
host. Containers reach them over the Docker network (`postgres:5432`,
`redis:6379`). Publish them to the host only when an actual development or
administration requirement exists, and only with a port that is free.

---

## 3. Local setup (native, no Docker)

```bash
# Python 3.12, linux/amd64 (what the lock was resolved for). Installs the exact,
# hash-checked set the images use; use requirements-dev.lock to run the tests.
pip install --require-hashes --no-deps --only-binary=:all: -r requirements-build.lock
pip install --require-hashes --no-deps --no-build-isolation --only-binary=:all: --no-binary=http-ece -r requirements.lock
cp .env.example .env                   # edit APP_SECRET_KEY, DATABASE_URL, REDIS_URL, OPENROUTER_API_KEY
createdb aiagent

python -m alembic upgrade head
# Pick a host port that is free on this machine (default 8001; if another
# project occupies it, leave that project untouched and choose an
# alternative, then set CORS/TRUSTED_HOSTS/NEXT_PUBLIC_API_URL accordingly).
python -m uvicorn app.main:app --host 0.0.0.0 --port 8001
```

Run the background processes in separate terminals:

```bash
# Chat worker: executes messages claimed from the transactional outbox.
python -m celery -A app.workers.celery_app.celery_app worker \
  --loglevel=info -Q chat

# Beat: required. It is the only process that polls the outbox.
python -m celery -A app.workers.celery_app.celery_app beat \
  --loglevel=info --schedule=/tmp/celerybeat-schedule --pidfile=/tmp/celerybeat.pid
```

`ENVIRONMENT` defaults to `development` for native runs. In production it
must be set explicitly:

- `ENVIRONMENT=production` (case-insensitive; only the exact word counts —
  `prod` does **not**) disables `/docs` and `/redoc`, rejects wildcard CORS,
  requires `TRUSTED_HOSTS`, and refuses to start with the placeholder secret
  or an `APP_SECRET_KEY` shorter than 32 characters.
- `TRUSTED_HOSTS` is a comma-separated Host-header allowlist. It is
  **required** when `ENVIRONMENT=production`; there is no safe default.
- `PROXY_TRUSTED_IPS` is an optional comma-separated CIDR list of reverse
  proxies whose `X-Forwarded-For`/`X-Forwarded-Proto` headers may be trusted
  for per-IP rate limiting and scheme detection. Leave it empty when there is
  no proxy, and never trust a range you do not control.

### Behind a reverse proxy / load balancer

Set `PROXY_TRUSTED_IPS` to the proxy addresses. The application's
`ProxyHeadersMiddleware` then consumes forwarded headers only from those
ranges. Trusting `*` (or the whole internet) lets a client spoof its address
and evade the per-IP rate limit. The per-user bucket is unaffected.

## 4. Required environment variables

These have no usable production defaults; startup or Compose interpolation
fails without them:

- `ENVIRONMENT` — `production` for a real deployment.
- `APP_SECRET_KEY` — JWT signing secret. Generate with
  `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
- `DATABASE_URL` — `postgresql+asyncpg://user:pass@host:5432/dbname`
- `REDIS_URL` — `redis://host:6379/0`
- `CELERY_BROKER_URL` — typically a different Redis DB index, e.g.
  `redis://host:6379/1`
- `OPENROUTER_API_KEY`
- `TRUSTED_HOSTS` — required in production (see above).
- Under Compose: `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`.

Everything else in `.env.example` has a working default; override as needed.
Never commit a real `.env` — only `.env.example` (placeholders only) belongs
in version control.

## 5. Database migrations

```bash
python -m alembic current              # show current revision
python -m alembic history              # show full chain
python -m alembic upgrade head         # apply all pending migrations
python -m alembic check                # confirm models and migrations agree
python -m alembic downgrade base       # destructive — dev/test only
python -m alembic revision --autogenerate -m "description"
```

The current single head is `d7f9b1c3e5a8` (live database verified on
2026-12-29). Earlier revisions in the chain deliberately restore
the sandbox-table revisions that were previously missing from the repository:

```
... → 04bbce1cafd7 (sandbox tables)
    → cb7169dfb163 (compatibility no-op)
    → 8a7b3c2d1e5f (outbox sandbox_id)
    → b7c41e9a2d63 (outbox delivery tracking)
```

`04bbce1cafd7` is the canonical owner of the `sandboxes` and
`sandbox_events` DDL. `cb7169dfb163` is intentionally a no-op: the original
revision duplicated that DDL and could never have applied after
`04bbce1cafd7`. Keep it in the graph so databases that recorded that revision
still resolve, but do not add DDL to it.

Before upgrading a database that predates this repair, take a backup and
compare its schema with `alembic check`. A database stamped at
`8a7b3c2d1e5f` can upgrade directly to `b7c41e9a2d63`; the new ancestors do
not re-run. Do not blindly downgrade a legacy database: `8a7b3c2d1e5f`'s
downgrade restores `outbox.message_id NOT NULL`, so any queued sandbox-only
outbox rows must be handled first.

Always review an autogenerated migration before applying it. `alembic/env.py`
must import the central model registrar (`app.database.models`); importing
individual model modules makes autogenerate silently miss tables.

## 6. Running tests

```bash
# Requires a real, running PostgreSQL and Redis. No SQLite and no mocked
# database are used. The suite commits and truncates real tables; never
# point DATABASE_URL at a database whose data you care about.
pip install -r requirements-dev.txt

python -m pytest tests/ -v
python -m pytest migration_tests/ -v
```

Verified in this repository state:

- `tests/` — **407 passed** (unit 279 including port-allocation, integration 23,
  api 75, security 30), run twice consecutively with zero residual
  users/messages/metrics/outbox/sandbox/refresh-token rows.
- `migration_tests/` — **6 passed** (static graph/head/schema checks; kept
  outside `tests/` so they do not load the application database fixture).
- Focused outbox, sandbox-hardening, AppArmor and migration suites — **97
  passed**.
- Frontend — **13 Vitest tests passed**; `npm run build` succeeds;
  `npm run lint` reports 0 errors and 15 pre-existing warnings.

The test fixtures are deliberately split:

- `db_session` holds an outer transaction and rolls it back, so ordinary
  tests cannot leak rows.
- `independent_session` / `independent_session_client` commit through the
  real engine, because production code paths (Celery workers, the SSE route)
  open their own sessions and cannot see uncommitted rows. Those fixtures
  explicitly truncate every application table before and after the test.

## 7. Celery workers and the transactional outbox

There is exactly one dispatch path from an API commit to background work:
the `outbox` table. Routes insert a durable outbox row in the same
transaction as the message/sandbox row; they never call Celery directly.

- **Beat** runs `app.workers.tasks.process_outbox` every
  `OUTBOX_POLL_INTERVAL_SECONDS` (default 2.0) with
  `OUTBOX_BATCH_SIZE` rows (default 50). Beat publishes to the `chat` queue.
- **`worker`** consumes `-Q chat`: outbox polling and chat execution.
- **`sandbox-worker`** consumes `-Q sandbox`: Docker-backed sandbox execution.
- The poller claims rows atomically (`pending → delivering`), publishes to the
  broker, and records `delivered` or returns the row to `pending` with
  `attempts` and `last_error`. Publication is at-least-once; the worker's
  message-status guard makes a duplicate delivery harmless.
- Invalid or unsupported outbox payloads are terminal: the row becomes
  `failed` and the target message/sandbox is failed so user-visible work
  cannot remain pending forever. Broker/network failures remain retryable.
- If Beat is not running, no chat or sandbox work is dispatched. Monitor the
  count of old `pending` rows and `attempts`/`last_error` when alerting.

Worker details:

- **Pool**: `threads`, not `prefork` or `gevent`. The workload is I/O-bound
  (LLM HTTP + database); threads avoid fork overhead while giving each task
  its own event loop via `asyncio.run()`.
- **Concurrency default 8**: validated against a local mock provider in this
  project's history; re-validate against the real provider's rate limits.
- **No result backend**: PostgreSQL is the source of truth for task state.
- **`acks_late=True`, `task_reject_on_worker_lost=True`**: a crashed
  worker's in-flight task is redelivered, not lost.
- Worker sessions use `NullPool`, never the API process's pooled engine — see
  `app/database/session.py`'s `new_worker_session_context()`.

### Stale-execution recovery (worker crash handling)

A worker that dies hard (OOM kill, `kill -9`, host loss) cannot run its own
failure handling, so its execution would stay `running` and its message
`pending` forever. `app/workers/execution_recovery.py` prevents that:

- **Lease.** While a worker runs an execution it refreshes
  `executions.heartbeat_at` every `EXECUTION_HEARTBEAT_INTERVAL_SECONDS`
  (default 15) on the database clock.
- **Reaper.** Beat runs `app.workers.tasks.recover_stale_executions` every
  `EXECUTION_RECOVERY_INTERVAL_SECONDS` (default 30) on the `chat` queue,
  at most `EXECUTION_RECOVERY_BATCH_SIZE` (50) executions per pass. Stale
  means `running` with no heartbeat for `EXECUTION_STALE_AFTER_SECONDS`
  (default 120, must be >= 3x the heartbeat interval — enforced at startup)
  or `pending`, already published, and unclaimed for
  `EXECUTION_PENDING_STALE_AFTER_SECONDS` (default 600).
- **Outcome per stale execution** (one transaction each, row-locked with
  `FOR UPDATE SKIP LOCKED`, so concurrent passes never double-process):
  - re-queued: execution back to `pending`, `recovery_count + 1`, and the
    outbox row reset to `pending` so the normal poller re-publishes it;
  - failed terminally (message, execution, `execution_failed` event with
    `error_type=ExecutionAbandoned`, metric) once `recovery_count` reaches
    `CELERY_TASK_MAX_RETRIES`, the execution is older than
    `EXECUTION_RECOVERY_MAX_AGE_SECONDS` (default 3600), or it has no
    dispatchable outbox row;
  - reconciled: if the message is already terminal, the execution row is
    closed to match it.
  No reply and no usage record is ever created by recovery.
- **Fencing.** `recovery_count` is the lease token. A stalled worker whose
  execution was re-queued sees the mismatch on its next heartbeat, cancels
  its attempt (`chat_task_lease_lost`) and writes nothing.
- **Detection time** after a crash is at most stale threshold + reaper
  interval (~150 s with defaults).
- **Monitoring.** Each recovered execution logs `execution_recovered`
  (WARNING) with `outcome`/`reason`; each non-empty pass logs
  `execution_recovery_pass`; the task result carries the same counts.
  `execution_recovery_error` or a steady stream of `execution_recovered`
  means workers are dying. If Beat or the chat worker is down, recovery does
  not run (same dependency as the outbox poller).
- Sandbox executions are NOT covered by this mechanism.

### Execution-event retention and archive

`execution_events` (the durable log behind SSE, stream resume, history and
orchestration resume) is bounded by `app.workers.tasks.retain_execution_events`
(Beat entry `retain-execution-events`, `control` queue, every
`EXECUTION_EVENT_RETENTION_INTERVAL_SECONDS`, default 300).
Logic: `app/services/execution_event_retention.py`.

- **Eligible:** only executions in `completed`/`failed`/`cancelled` (no code
  path reopens one; recovery acts on open executions only), judged by
  `completed_at`. Pending/running executions are never touched at any age.
- **Compaction:** after `EXECUTION_EVENT_DELTA_RETENTION_HOURS` (24) the
  `reply_delta` rows are deleted. Measured as the dominant event type (one
  row per 100 ms streaming flush); fully superseded by the message row and
  `message_update`. Marker: `executions.events_compacted_at`.
- **Archive:** after `EXECUTION_EVENT_ARCHIVE_AFTER_DAYS` (30, must be >= the
  delta window) every remaining event moves to `execution_events_archive`
  (event_id, sequence, created_at unchanged). Marker:
  `executions.events_archived_at`. `ExecutionEventRepository` reads the
  union of both tables, so `GET /api/v1/executions/{id}/events`, SSE replay
  and resume return archived history unchanged. Archived rows are kept until
  the conversation/user is deleted (FK cascade); there is no archive purge.
- **Safety:** one transaction per batch of `EXECUTION_EVENT_RETENTION_BATCH_SIZE`
  (200) executions, locked `FOR UPDATE SKIP LOCKED` (conflicts with the
  event-append lock, so concurrent writers are never lost; busy rows wait for
  the next pass; concurrent passes take disjoint batches). At most
  `EXECUTION_EVENT_RETENTION_MAX_BATCHES` (20) per tick. Interrupted batches
  roll back whole; the markers make re-runs idempotent.
- **Monitoring:** worker metrics
  `aiagent_execution_event_retention_rows_total{action=archived|compacted}`,
  `..._failures_total{phase}`, `..._pass_duration_seconds`,
  `..._backlog{phase=compact|archive}` (a backlog that keeps growing means
  the task is not keeping up or not running); log `execution_event_retention_pass`
  per pass, `execution_event_retention_batch_failed` on errors.
- **Disk:** deleted rows free space for reuse by autovacuum; the hot table's
  file does not shrink without `VACUUM FULL`/`pg_repack` (operator decision).
- **First run after deploy** works through the existing history at
  20 x 200 executions per tick (bench: ~19 ms per batch).
- `EXECUTION_EVENT_RETENTION_ENABLED=false` disables it.

### Usage cost and `MODEL_PRICING`

`usage_records.cost_usd` is computed in the worker from `MODEL_PRICING`, a
single-quoted one-line JSON object in `.env` keyed by the exact provider
model id, with `input_per_token` and `output_per_token` in USD per token.

- A model that is not listed is recorded with cost `0.000000`,
  `metadata.pricing_status = "unconfigured"` and a
  `usage_pricing_unconfigured` warning. Prices are never guessed.
- Each record snapshots the price applied in `metadata`, so later price
  changes do not rewrite history. Existing records are never backfilled.
- Malformed `MODEL_PRICING` stops the API/worker at startup.
- Source of truth for OpenRouter models:
  `https://openrouter.ai/api/v1/models` (`pricing.prompt` /
  `pricing.completion`, already USD per token). These are list prices;
  OpenRouter may route a request to a provider with a different rate, so
  `cost_usd` is an estimate, not the invoice. Re-check prices whenever the
  configured models change.
- Not counted: Task Analyzer and self-review calls (their tokens are not
  part of `usage_records`).

## 8. Sandbox security prerequisites

Sandbox containers are launched by the `sandbox-worker` through a restricted
Docker socket proxy. The following host/deployment prerequisites are not
optional:

1. **Workspace directory** — an absolute path mounted at the *same* path in
   the worker and on the Docker host (the daemon resolves bind-mount sources
   on the host). The host directory must be writable by uid/gid 1000:

   ```bash
   sudo install -d -o 1000 -g 1000 -m 0700 /var/lib/ai-agent-sandbox/workspaces
   ```

   Set `SANDBOX_WORKSPACE_ROOT` to that path. Compose bind-mounts it
   identically; do not point it at a path that exists only inside the worker.
2. **Seccomp profile** — `SANDBOX_SECCOMP_PROFILE` defaults to
   `/etc/docker/seccomp-profile.json`; the image copies the repository
   profile there. The worker fails closed (before invoking Docker) if the
   file is missing.
3. **AppArmor profile** — the repository profile is **not loaded by the
   application**. An operator with host root must install and load it
   (`deploy/apparmor.sh` or `apparmor_parser -r
   /etc/apparmor.d/docker-sandbox`) and verify that
   `/sys/kernel/security/apparmor/profiles` contains
   `docker-sandbox (enforce)`. Passing the parser check
   (`apparmor_parser -Q -K`) only proves syntax.
4. **Docker socket proxy** — only `sandbox-worker` joins the internal
   `sandbox_control` network. The proxy is pinned to
   `tecnativa/docker-socket-proxy:v0.5.0`, runs read-only with all
   capabilities dropped, and allows only the container/image/POST surface
   needed to run a sandbox. `EXEC`, volume, network, build, auth and swarm
   APIs are denied. Do not publish its port or mount the Docker socket into
   the application containers.

The sandbox container itself is launched with `--read-only`,
`--network none`, `--cap-drop ALL`, `no-new-privileges`, a non-root uid/gid,
memory/PID/ulimit caps, `--init`, and a `noexec,nosuid,nodev` scratch tmpfs
at `/tmp` owned by uid/gid 1000 (mode `0700`). `/tmp` is the only writable
path: the workspace bind mount at `/workspace/src` is read-only, and the
AppArmor profile grants write access under `/tmp` only, so the scratch tmpfs
must not be moved under `/workspace`. These controls are repository-verified;
their kernel enforcement is a host-validation step (see §13).

## 9. Health and readiness

- `GET /health` — liveness only, no dependency checks.
- `GET /ready` — checks PostgreSQL, Redis and the Celery broker (each bounded
  to 2 s), returns 503 + `Retry-After` if any is down or the process is draining.

Use `/health` for a process-liveness probe and `/ready` for traffic
readiness behind an orchestrator.

> Phase 15 (observability, alerting, scaling, backup/restore, CI/CD, rollout and
> rollback, secret rotation, cost operations): see `docs/OPERATIONS.md`.

## 10. Graceful shutdown

The FastAPI `lifespan` context disposes the database engine on shutdown. A
`SIGTERM` to `uvicorn` triggers this. Celery workers use late
acknowledgements and `task_reject_on_worker_lost`, so an interrupted task is
redelivered.

## 11. Docker and Compose

`Dockerfile` is a multi-stage build: a builder installs runtime dependencies
into an isolated prefix, the runtime stage is non-root `appuser` and contains
no compiler or test tooling, and a separate `test` stage adds pytest and
AppArmor tooling only for tests.

`docker-compose.yml` provides:

- `postgres`, `redis` — no published host ports; healthchecked.
- `migrate` — one-shot `alembic upgrade head`, runs before application
  services.
- `api`, `worker`, `beat`, `sandbox-worker` — same image, separate commands.
- `docker-socket-proxy` — restricted Docker API for the sandbox worker only.
- `test` — an opt-in profile that runs the suite against the real services.

All application containers (`migrate`, `api`, `worker`, `beat`,
`sandbox-worker`) run with `read_only: true`, `cap_drop: ALL`,
`no-new-privileges:true`, and a writable `/tmp` tmpfs. `sandbox-worker` also
receives the workspace bind mount and joins `sandbox_control`.

`ENVIRONMENT` is mandatory in Compose interpolation; omitting it fails
config generation instead of silently running production in development mode:

```bash
cp .env.example .env     # set ENVIRONMENT, APP_SECRET_KEY, POSTGRES_PASSWORD, OPENROUTER_API_KEY, TRUSTED_HOSTS
docker compose config --quiet
docker compose up --build
```

**Verification status (be precise):** `docker compose config` validates with
the required variables, and fails when `ENVIRONMENT` is missing. The
Compose/security wiring, Dockerfile, `.env.example`, migration path and
sandbox launch arguments are covered by static/unit tests. On the
development host a real `docker compose build`/`up`, a sandbox job submitted
through the API, and the AppArmor/seccomp enforcement check were performed on
2026-11-14 (python runtime only). Every other host must repeat them. See
`DEPLOYMENT_GATE.md` §3 for the evidence and the C4 status.

## 12. Observability in production

- Structured JSON logs to stdout — pipe to your log aggregator; no
  vendor-specific SDK is baked in.
- Every log line carries a `request_id`, correlated from the originating
  HTTP request through to Celery worker execution.
- Query `GET /api/v1/metrics/summary?since_hours=N` for aggregated success
  rate, latency, retry rate, model usage and agent usage from
  `execution_metrics`.
- No RBAC exists yet: the metrics endpoint is available to any authenticated
  user (registration is open), and it exposes platform-wide aggregates only.
  Documented limitation, not an oversight.

## 13. Known production gaps

- **C4 sandbox confinement is verified on the development host only**
  (2026-11-14, python runtime; `DEPLOYMENT_GATE.md` §3). A new host is
  unverified until the profile is loaded there and a real sandbox job is shown
  to be confined. Do not treat the passing suite as proof of host confinement.
- The `node` sandbox runtime (`node:20-slim`) is verified on the development
  host only (2026-11-14, `tests/integration/test_sandbox_node_runtime.py`,
  launched from the host, not through the redeployed `sandbox-worker`). Both
  runtimes are started with an explicit `--entrypoint` because the node
  image's `docker-entrypoint.sh` wrapper is denied by the AppArmor profile.
  Pre-pull `node:20-slim` on the Docker host; those tests skip when it is
  absent.
- Inside a sandbox, files and subdirectories under `/tmp` are fully usable by
  uid/gid 1000, but listing `/tmp` itself is denied (`EACCES`) for both
  runtimes: the profile grants `/tmp/** rw` and no rule for `/tmp/`. Fixing
  it means changing and reloading the host profile, which needs approval.
- Stale-execution recovery covers chat executions only. Sandbox rows have
  no lease/reaper; `recover_stale_sandboxes` exists in
  `app/workers/tasks.py` but is not scheduled.
- Usage cost uses provider list prices and excludes Task Analyzer and
  self-review tokens (see "Usage cost and `MODEL_PRICING`").
- No load testing against a real OpenRouter account's rate limits.
- No account verification (email) or password-reset flow.
- No multi-instance deployment has been tested; the architecture is designed
  to be stateless, but replica-count > 1 is unverified.
- Login for an unknown username skips Argon2 verification, so response time
  can reveal whether a username exists. Registration already reveals this
  via 409, but the login path is not constant-time.
- Usernames are case-sensitive (`Alice` and `alice` differ); normalization is
  a product decision requiring a data migration.
- Revoking a refresh-token family does not revoke already-issued access
  tokens; they remain valid until expiry or logout.
- The Redis-backed controls (rate limiter, SSE stream cap) fail open if
  Redis is unavailable (logged), trading enforcement for availability.
- `.env.example` ships example `DATABASE_URL` credentials
  (`aiagent:aiagent`) for native local runs. Compose overrides it and
  refuses to start without `POSTGRES_PASSWORD`; use a real password
  anywhere else.
- An SSE stream's lifetime cap counts polling intervals, not wall-clock
  time, so a very slow database can extend a stream slightly past
  `MAX_STREAM_SECONDS`; its slot expires on its own.
- Usernames appear in two structured log events
  (`registration_failed_duplicate_username`, `user_registered`); they are
  deliberately not logged on failed logins.
- Dependency advisories: re-check at release time with
  `python scripts/dependency_report.py --fail-on high`, which scans the exact
  locks (`requirements.lock`, `requirements-dev.lock`) and `npm audit`.
  JWTs are handled by PyJWT; `python-jose` and `ecdsa` are no longer installed.

## Execution time bounds (LLM calls and chat executions)

Three independent wall-clock bounds apply; all are configured in `.env`
(see `.env.example`) and defined in `app/core/config.py`.

| Setting | Default | Bounds | On expiry |
|---|---|---|---|
| `LLM_REQUEST_TIMEOUT_SECONDS` | 30 | one network operation (connect / each read) | `ProviderTimeoutError` |
| `LLM_REQUEST_TOTAL_TIMEOUT_SECONDS` | 90 | one whole provider request | connection closed, `ProviderTimeoutError` |
| `TASK_ANALYSIS_TIMEOUT_SECONDS` | 30 | the Task Analyzer's provider request (inside `POST .../messages`) | HTTP 502 `task_analysis_failed`, nothing persisted |
| `CHAT_EXECUTION_TIMEOUT_SECONDS` | 300 | one attempt of a whole chat execution in the worker | attempt cancelled; message + execution marked `failed`, `execution_failed` event, **no retry** |

Token streaming: `LLM_STREAMING_ENABLED` (default `true`) makes the worker
request the chat reply with `stream: true` and persist it as `reply_delta`
execution events, coalesced per `LLM_STREAM_FLUSH_INTERVAL_MS` (default
100). Both timeouts above apply to a streaming request unchanged; a stream
that ends without the provider's finish marker is a `ProviderError`.

SSE delivery: after a commit that wrote execution events, the writer
publishes an empty Redis Pub/Sub notification for the conversation
(`app/cache/event_notifier.py`); each API process holds one pattern
subscription and wakes that conversation's streams, which then re-read
PostgreSQL from their cursor. Redis is never the source of truth: a lost
notification only delays delivery to the next fallback poll
(`SSE_FALLBACK_POLL_SECONDS`, default 2.0; 0.5 s while the subscription is
down). Channels include the Redis database index from `REDIS_URL`, because
Pub/Sub is global to a Redis server.

The per-operation timeout alone does not bound a request: OpenRouter keeps
a non-streaming connection alive with whitespace while a model is queued,
which resets a per-read timeout indefinitely.

`CELERY_TASK_SOFT_TIME_LIMIT` / `CELERY_TASK_TIME_LIMIT` are **not enforced**
on the `threads` worker pool this project uses; `CHAT_EXECUTION_TIMEOUT_SECONDS`
is the effective limit for chat executions.

A provider timeout or rate limit is retried by Celery up to
`CELERY_TASK_MAX_RETRIES` times; each attempt gets its own execution budget.

`TASK_ANALYSIS_MODEL` (empty = `MODEL_FOR_LOW_COMPLEXITY`) must not be a
reasoning model: with `TASK_ANALYSIS_MAX_TOKENS` applied such a model can
return no content, and analysis is fail-closed, so every chat request would
be rejected.

## Database backups before migrations

Backups are written outside the Docker build context, e.g.
`../backups/aiagent_pre_<revision>_<timestamp>.dump` (`pg_dump -Fc`, mode 600),
and validated by restoring into a scratch database on the same server and
comparing per-table row counts before the migration is applied.

---

## Platform features: operations (added 2026-11-16)

### Images and first start
PostgreSQL now runs from `deploy/postgres/Dockerfile` (`postgres:16-alpine` + pgvector 0.8.0,
same base image as before so existing data volumes are reused). `docker compose build` builds it.
Back up before upgrading an existing deployment (below), then:

```
docker compose build
docker compose run --rm migrate          # alembic upgrade head (b1c5d4e6f7a8)
docker compose up -d --no-deps api worker beat sandbox-worker
docker compose exec -it api python -m app.maintenance.manage_users bootstrap-admin <username>   # first admin (prompts for the password)
```
No account is made admin by the migration. `manage_users` refuses to demote the last admin.

### New configuration
See `.env.example` ("Platform features"). Notable: `MODEL_FALLBACKS`, `QUOTA_DEFAULT_*`,
`MAX_UPLOAD_BYTES`, `APPROVAL_TIMEOUT_SECONDS` (must be < `CHAT_EXECUTION_TIMEOUT_SECONDS`),
`EMBEDDING_*` (empty key reuses `OPENROUTER_API_KEY`), `METRICS_TOKEN` (>= 24 chars; empty disables `/metrics`).
Uploaded files live in the `file_data` volume mounted on `api` and `worker`.

### CORS
`CORS_ALLOWED_ORIGINS` must list the frontend origin exactly. Methods GET/POST/PUT/PATCH/DELETE/OPTIONS and
headers Authorization, Content-Type, Last-Event-ID, X-Request-ID are allowed (earlier builds omitted PATCH/PUT/DELETE).

### Backup and recovery
```
BACKUP_KEY_FILE=/home/ali/.config/aiagent/backup.key scripts/backup.sh /home/ali/aiagent-backups
BACKUP_KEY_FILE=... scripts/restore.sh verify /home/ali/aiagent-backups/aiagent_<ts>
BACKUP_KEY_FILE=... scripts/restore.sh database /home/ali/aiagent-backups/aiagent_<ts> <new_db>
BACKUP_KEY_FILE=... scripts/restore.sh files /home/ali/aiagent-backups/aiagent_<ts> <empty_dir>
```
Backups are AES-256-GCM encrypted, verified and recorded in a status JSON mounted read-only into API/worker
(`BACKUP_STATUS_FILE`); the backup directory lives outside the Docker build context. Durable state = PostgreSQL
+ `file_data`; Redis is ephemeral. A nightly user cron is installed on the development host and
`scripts/deploy.sh --backup` takes a verified backup before rollout. Copy output off-host and keep key copies
offline/separate. **Restore** and **migration rollback**: follow `docs/DATABASE_RECOVERY_RUNBOOK.md`.
`scripts/restore.sh database` restores into a NEW database (never over the live one) and handles encrypted
sets. Rehearse with `scripts/restore_drill.sh <set> --live-revision <rev>` (disposable server) after every
schema change.
Audit logs are never deleted by the application; retention is the operator's decision.

### Production overlay and scaling
`docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d` adds resource limits, binds the API to
`127.0.0.1` (`API_BIND`), and runs `WORKER_REPLICAS` chat workers (default 2). Scale with
`--scale worker=N`; keep **exactly one** `beat`. API replicas are possible behind a load balancer only after
`FileStorage` is moved off the single local volume (see Known limitations in ARCHITECTURE.md). Terminate TLS in a
reverse proxy and set `TRUSTED_HOSTS` and `PROXY_TRUSTED_IPS`. The overlay has been validated with
`docker compose config` and was deployed successfully on the development host on 2026-12-29 (API on
`127.0.0.1:8001`, 2 workers, beat, PostgreSQL/Redis production settings, docker-socket-proxy and
sandbox-worker healthy; live database at `d7f9b1c3e5a8`). The frontend is served separately on the host
(`next start`, port `3001` in the live CORS config) and no public TLS reverse proxy is configured on this
development host yet.

### Monitoring
Set `METRICS_TOKEN`, scrape `GET /metrics` with `Authorization: Bearer <token>`, and load
`deploy/monitoring/prometheus-alerts.yml`. Gauges: executions, outbox rows and oldest-pending age, background jobs,
users; counters/histogram: HTTP requests by route template. Health: `/health` (liveness), `/ready` (DB + Redis).
The admin dashboard (`/admin`) shows the same queue figures plus the audit log.

### Runbooks
- **Outbox backlog** (`OutboxBacklog`): `docker compose logs beat worker`; confirm beat is running and Redis is healthy; rows are never lost, they publish when the broker returns.
- **Job/run stuck**: stale `running` jobs are failed by the reaper after `JOB_STALE_AFTER_SECONDS`; a user can cancel any run/execution.
- **Approval never answered**: it expires after `APPROVAL_TIMEOUT_SECONDS` and the tool is treated as not approved.
- **Provider outage**: set `MODEL_FALLBACKS`; fallbacks appear as `model_fallback` events and are costed per model.
- **User locked out / abuse**: `PATCH /admin/users/{id}` `{"is_active": false}` ends sessions immediately; check `/admin/audit-logs`.

## Production-readiness additions (2026-11-16)

### First administrator (no default credentials)
`docker compose exec -it api python -m app.maintenance.manage_users bootstrap-admin <username>`
creates the first admin on a fresh install. The password is typed at a hidden prompt (twice), or
read from stdin (`--password-stdin`) or from `BOOTSTRAP_ADMIN_PASSWORD` for non-interactive
provisioning (unset it afterwards); it is never an argument and never stored in the repo. It applies
the registration rules, takes an advisory lock, **refuses once any admin exists** and never modifies an
existing account (use `promote` for those). Audited as `cli.user.bootstrap_admin` (no actor).

### Metrics token
`scripts/provision_metrics_token.sh` generates a 192-bit `METRICS_TOKEN`, writes it to `.env` and to
`secrets/metrics_token` (0600, git-ignored) for Prometheus' `authorization.credentials_file`
(`deploy/monitoring/prometheus-scrape.example.yml`); the token is never printed; `--rotate` replaces it.
Restart `api` for it to take effect. `/metrics` answers 404 with no token configured, 401 without or with a
wrong bearer token. Do not publish `/metrics` through a public reverse-proxy route.

### Rehearsing the production overlay
`scripts/rehearse_production.sh up` builds and starts `docker-compose.yml + docker-compose.prod.yml
(+ docker-compose.minio.yml)` as a separate Compose project `aiagent-rehearsal` (own containers, network,
volumes, images; host port 18001 by default, refused if occupied; throw-away secrets; placeholder LLM key).
It omits docker-socket-proxy and sandbox-worker, so the sandbox path is **not** covered. `down` removes only
that project. The live stack is never touched.

### Workflow recovery, retry and approvals
* Worker death: the stale-job reaper **re-queues** a workflow run's job (up to `JOB_MAX_ATTEMPTS`, default 3)
  instead of failing it; the next attempt resumes from the durable `step_results` -- completed steps are not
  re-executed. A step that was mid-flight is re-run (at-least-once). The job's attempt number fences a
  slow-but-alive old worker out of heartbeat/completion. Out of attempts -> the run fails.
* `POST /api/v1/workflow-runs/{id}/retry` re-queues a **failed** run in place (completed steps kept); not for
  cancelled runs; audited as `workflow.run.retry`.
* Approval-gated tools inside workflows: with `WORKFLOW_APPROVAL_MODE=ask` (default) the owner is notified and
  decides via `/api/v1/approvals/{id}/approve|reject`; silence for `APPROVAL_TIMEOUT_SECONDS`, rejection, more than
  `WORKFLOW_MAX_APPROVALS_PER_RUN` requests, or `WORKFLOW_APPROVAL_MODE=deny` all mean denied. Pending requests are
  closed when the run ends, is cancelled or resumed. Startup requires `APPROVAL_TIMEOUT_SECONDS < WORKFLOW_RUN_TIMEOUT_SECONDS`.
  Known gap: tokens spent by a crashed attempt's completed steps are not recorded in usage/quota.

### Object storage (S3 / MinIO)
`FILE_STORAGE_BACKEND=local` (default) is unchanged. For `s3` set `S3_BUCKET`, `S3_ENDPOINT_URL` (MinIO),
`S3_ACCESS_KEY_ID/S3_SECRET_ACCESS_KEY` (empty = AWS credential chain), optional `S3_KEY_PREFIX`,
`S3_USE_PATH_STYLE`, `S3_SERVER_SIDE_ENCRYPTION`. Production requires an `https://` endpoint unless
`S3_ALLOW_INSECURE_ENDPOINT=true` (private network). Switching: (1) set the S3 variables, (2) run
`docker compose run --rm --no-deps api python -m app.maintenance.migrate_file_storage [--dry-run]` with the
`file_data` volume still mounted (copies + SHA-256 verifies, idempotent, never deletes), (3) set
`FILE_STORAGE_BACKEND=s3`, recreate api/worker, (4) re-run the tool for uploads made in between, (5) keep the
local volume until verified. `docker-compose.minio.yml` adds a private MinIO (no host port); pin `MINIO_IMAGE`.
Backups: `scripts/backup.sh` covers the `file_data` volume only -- with `s3` the bucket needs its own
backup/versioning policy.

### Build fix
`docker-compose.yml` now builds `target: runtime`; previously the default (last) stage `test` shipped pytest
into every container. `packaging` is now a declared dependency (kombu imports it).

## Python dependency lock

`requirements.txt` and `requirements-dev.txt` list the top-level dependencies.
Builds never resolve from them. The Dockerfile, CI and
`scripts/build_release_images.sh` install `requirements.lock` /
`requirements-dev.lock` with `pip install --require-hashes --no-deps`. These
files pin every transitive package to an exact version and sha256 hash, resolved
for Python 3.12 on linux/amd64 in `python:3.12-slim`. Wheels only
(`--only-binary=:all:`), with one exception, `http-ece` (`SDIST_ONLY` in the
Dockerfile): it is published only as an sdist. It is built from its hashed sdist
with `--no-build-isolation`, against the setuptools/wheel pinned in
`requirements-build.lock`, so no unpinned build backend is downloaded.

- To change a dependency, edit the `.txt` input, run `scripts/lock_python_deps.sh`
  (or add `--upgrade` to take newer versions on purpose), review the lock diff and
  commit both files.
- If a new dependency is sdist-only, the build fails on `--only-binary`; add it to
  `SDIST_ONLY` in the Dockerfile and to the CI install lines, after reviewing it.
- `scripts/check_python_lock.py` fails if a lock entry is unpinned or unhashed, if
  a lock is stale against its input, or if the dev and prod pins disagree. It runs
  in CI and in the unit suite.
- `build_release_images.sh` also fails when the built image's `pip freeze` differs
  from the lock in any package or version, or when `pip check` fails.


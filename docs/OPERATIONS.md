# Operations Guide (Phase 15)

Everything below exists in the repository and has a test or a recorded manual
check; where something needs a human/host/GitHub setting, it says so under
**Prerequisites**. Related: `DEPLOYMENT.md` (setup), `docs/BILLING.md`,
`C4_PRODUCTION_READINESS_REPORT.md` (sandbox confinement).

## 1. Observability

| Capability | Where |
|---|---|
| Structured JSON logs, secrets masked | `app/core/logging.py`, `app/core/redaction.py` |
| Request correlation (`X-Request-ID`, `X-Trace-ID`) | `app/api/middleware/request_id.py` |
| Distributed tracing (W3C `traceparent`) | `app/core/tracing.py`, outbox payload, Celery headers (`app/workers/worker_ops.py`) |
| Service-level metrics | `app/core/metrics.py` (flow), `app/services/ops_metrics_service.py` (state), `GET /metrics` |
| Worker metrics | `WORKER_METRICS_PORT` (private network only) |

**Tracing.** An inbound valid `traceparent` is continued; otherwise a trace starts.
`trace_id`/`span_id` appear on every log line. The id survives the transactional
outbox (`outbox.payload.traceparent`) and Celery message headers, so one trace id
joins the HTTP request, the Beat-published task and the worker's logs. `span()`
emits a `trace_span` log event and a histogram sample. There is no OTLP exporter
(no SDK dependency); the ids are standard so one can be added without code changes
to call sites. A client-supplied `X-Request-ID` is accepted only if it matches
`^[A-Za-z0-9._:-]{8,64}$` (no log forging).

**Redaction.** Bearer/JWT/`sk-`/Stripe/AWS keys, DSN passwords, `password=`/`token=`
pairs and sensitive field names (`password`, `secret`, `token`, `api_key`,
`authorization`, `cookie`, ...) are masked in messages, tracebacks and `extra`
fields. Names that only *identify* something (`token_family_id`, `api_key_id`) are not masked.

**Metrics** (all behind `METRICS_TOKEN`; aggregates only, no user identifiers):
HTTP rate/latency, DB connections/pool/slow queries/query latency, Redis memory/latency/evictions,
queue depth, live workers per queue, executions/outbox/jobs, sandbox and browser outcomes,
billing webhook/payment state, provider calls/latency/circuit state, provider cost,
volume usage, backup age/verified/encrypted, open alerts, audit-seal lag, security events,
release info. `deploy/monitoring/grafana-dashboard.json` (43 panels) and
`deploy/monitoring/prometheus-alerts.yml` (27 rules) reference only metrics that exist --
`tests/api/test_ops_dashboards.py` enforces it.

## 2. Operational dashboards

* **Grafana**: import `deploy/monitoring/grafana-dashboard.json` (sections: API, Database,
  Redis, Workers & queues, Sandbox & browser, Billing, Providers & cost, Resources/backup/security).
* **Admin API** (`admin:ops:read`; the `admin` role has it): `GET /api/v1/admin/ops/summary` is a
  single JSON snapshot of the same sections plus open alerts, audit-seal state and connection
  capacity; `/costs`, `/security-events`, `/database/advice`, `/audit-integrity`.

## 3. Alerting

Rules are defined in `app/services/alert_rules.py` (23 rules: outbox/queue backlog, missing workers,
execution failure ratio, DB connections/long transactions, Redis memory, dependency down, disk,
sandbox/browser failures, payment and billing-webhook failures, open circuit, stale/unverified backup,
user/org cost budgets, platform daily spend, security failures, audit integrity).

* Thresholds, severity (`info|warn|page`), cooldown and enablement are editable at runtime:
  `PUT /api/v1/admin/ops/alert-rules/{key}` (audited; `reset: true` restores defaults).
* Evaluation runs every `ALERT_EVALUATION_INTERVAL_SECONDS` (Beat → control queue) or on demand
  (`POST /alerts/evaluate`). One **incident** per `rule:subject` (unique partial index): repeated
  evaluations refresh it, a cleared condition resolves it, reminders respect the cooldown, and
  `POST /alerts/{id}/acknowledge` silences reminders. A rule that raises is skipped and never
  mass-resolves incidents.
* Notification: always a structured log line; with `ALERT_WEBHOOK_URL` also an HMAC-SHA256 signed
  POST (`X-Alert-Timestamp`, `X-Alert-Signature: sha256=hex(HMAC(secret, ts + "." + body))`),
  guarded by a circuit breaker. https and a ≥24-char secret are required in production.
* Budget alerts: `budget_users` / `budget_orgs` fire at the configured share of each user's/org's
  monthly cost limit (top 200 spenders scanned per pass); `platform_daily_cost` is disabled until a USD threshold is set.

## 4. Reliability

* `/health` liveness (no dependencies). `/ready`: PostgreSQL, Redis and broker, each bounded to 2 s,
  503 + `Retry-After` while draining; the body carries per-dependency status only.
* DB/Redis outages and pool exhaustion return **503 + Retry-After** (not 500).
* Circuit breakers (`app/core/circuit_breaker.py`) wrap OpenRouter and Stripe: `CIRCUIT_FAILURE_THRESHOLD`
  consecutive provider-health failures open it for `CIRCUIT_RESET_TIMEOUT_SECONDS`, then one probe is
  allowed. 4xx/429 never trip it. An open circuit raises `ProviderCircuitOpenError`, a subclass of the
  rate-limit error, so Celery's existing backoff and model fallback apply. State is per process by design.
* Retries: unchanged and reused (Celery `max_retries`, Stripe request retries, outbox redelivery,
  stale-execution/job reapers).
* Shutdown: uvicorn `--timeout-graceful-shutdown`, `stop_grace_period` 40 s (API) / 330 s (worker,
  ≥ `CHAT_EXECUTION_TIMEOUT_SECONDS`) / 120 s (sandbox). Celery warm-shutdown finishes running tasks;
  `acks_late` + `reject_on_worker_lost` redeliver anything interrupted.

## 5. Scaling

`docker-compose.scale.yml` splits background work into queues with their own worker pools:
`chat`, `jobs`, `control` (outbox, reapers, webhooks, alerts, audit sealing), `billing`, `sandbox`.
Defaults (`QUEUE_*=chat`) keep the legacy single queue; the overlay sets the names for **every**
service together so a queue can never be left without a consumer (`validate_env.py` enforces this).

```
docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.scale.yml up -d \
    --scale worker=4 --scale worker-jobs=2          # Beat stays at exactly 1
```

Concurrency: `CELERY_WORKER_CONCURRENCY` per pool (`JOBS_/CONTROL_/BILLING_WORKER_CONCURRENCY` in the overlay).
**Connection budget**: `api_replicas × (DB_POOL_SIZE + DB_MAX_OVERFLOW) + worker_replicas × concurrency`
must stay below `max_connections` minus ~10 (prod overlay: 200). `/admin/ops/summary` → `capacity` shows
the per-replica figures next to PostgreSQL's `max_connections`.

## 6. Database operations

* Pool: `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT_SECONDS`, `DB_POOL_RECYCLE_SECONDS`.
* Query monitoring: every statement is timed (histogram by operation); statements slower than
  `DB_SLOW_QUERY_MS` are logged **without bound parameters**. `pg_stat_statements` is preloaded by the
  prod overlay (`CREATE EXTENSION pg_stat_statements;` once per database).
* `GET /admin/ops/database/advice`: foreign keys without an index, unused indexes (>1 MB, never scanned),
  dead-tuple bloat, sequential-scan-heavy tables, top statements by total time.
* Migrations: `alembic` runs with `lock_timeout` (10 s, `MIGRATION_LOCK_TIMEOUT_MS`) so a blocked DDL
  fails the transactional migration instead of stalling production; `scripts/migration_gate.py --since <ref>`
  (CI) rejects new destructive/locking operations unless the file carries
  `# migration-safety: approved <reason>`. Historical migrations pre-date the gate and are not re-screened.
  Policy: expand/contract -- the previous release must run against the new schema (rollback never downgrades).

## 7. Backup & disaster recovery

```
python -m app.maintenance.backup_crypt genkey /secure/backup.key      # once; keep a copy OFFLINE
BACKUP_KEY_FILE=/secure/backup.key scripts/backup.sh /backups          # nightly (cron/systemd timer)
BACKUP_KEY_FILE=... scripts/restore.sh verify   /backups/aiagent_<ts>  # prove restorability (scratch DB)
BACKUP_KEY_FILE=... scripts/restore.sh database /backups/aiagent_<ts> aiagent_restored   # NEW database only
BACKUP_KEY_FILE=... scripts/restore.sh files    /backups/aiagent_<ts> /new/empty/dir
```

* Encryption: AES-256-GCM, 1 MiB authenticated chunks, scrypt-derived key, final-chunk flag in the AAD
  (truncation/reorder/extension/bit-flip all fail). Plaintext never touches disk (pipe).
* A set counts only after: encrypted stream authenticated, dump TOC readable by `pg_restore`, files
  archive listable, `.sha256` written. Only then `backup_status.json` is updated (mount the directory
  read-only and set `BACKUP_STATUS_FILE` to alert on staleness/unverified/unencrypted) and retention runs
  (`BACKUP_RETENTION_DAYS`=14, never fewer than `BACKUP_MIN_KEEP`=3 sets). A failure removes the partial set
  and exits non-zero; the old status stays, so staleness alerts fire.
* Restore never overwrites: `database` refuses an existing name, `files` refuses a non-empty directory.
* Step-by-step backup / restore / migration-rollback procedure, with tested vs untested steps and the
  per-migration downgrade risks: `docs/DATABASE_RECOVERY_RUNBOOK.md`.
* **Disaster recovery runbook** (manual cut-over by design): (1) stop API/workers/beat; (2) `restore.sh database`
  into a new name; (3) check `alembic_version` matches the release you will run; (4) point `DATABASE_URL`
  at the new database; (5) `restore.sh files` into a fresh volume and mount it; (6) start Postgres-dependent
  services, `GET /ready`, `GET /admin/ops/summary`; (7) run `POST /admin/ops/alerts/evaluate`.
  Redis is ephemeral and is not restored: sessions' revocation list and rate-limit counters start empty
  (users may need to log in again; revoke-all via key rotation if compromise is suspected).

## 8. CI/CD

`.github/workflows/ci.yml`: lint (syntax class), shell parse, **migration safety gate**, migrations
apply/`alembic check`/downgrade/upgrade, tests, **dependency vulnerability report** (fails on high+),
frontend type/lint/test/build/audit, **gitleaks**, image build + **Trivy** (fixable HIGH/CRITICAL fails).
`security.yml`: CodeQL, dependency-review (PRs), weekly full dependency report. `dependabot.yml`: pip, npm,
Docker, Actions. `release.yml`: a `vX.Y.Z` tag re-runs CI, builds the image with provenance + SBOM,
scans it, attests it; **deploy is a separate manual `workflow_dispatch` job** bound to a GitHub Environment
(required reviewers) and gated by the repository variable `DEPLOY_ENABLED=true`. Tagging never deploys.

## 9. Deployment safety

`scripts/validate_env.py --env-file F --environment production` (reuses the application's own startup
validators, never prints values) → `scripts/deploy.sh` (validate → snapshot rollback images → optional
verified backup → build → migrate → API (`/ready`) → workers (healthy) → beat → sandbox-worker → verify
alembic head; **automatic rollback** of touched services on any failure; `--dry-run` shows the plan).
Staging = the same script with `--environment staging --env-file .env.staging` and its own compose project
(`COMPOSE_PROJECT_NAME`) and ports (see `DEPLOYMENT.md` §2); the validator forbids live Stripe keys in staging.

## 10. Security operations

* **Secret rotation** (`APP_SECRET_KEY`): set the new value and `APP_SECRET_KEY_PREVIOUS=<old>`; deploy
  (tokens, stored credentials and audit seals keep working); run
  `python -m app.maintenance.rotate_secrets --apply` (dry-run without `--apply`; idempotent; reports rows
  nothing can decrypt, never overwrites them); after the access-token lifetime passes, remove
  `APP_SECRET_KEY_PREVIOUS`. Credentials pinned by `MARKETPLACE_ENCRYPTION_KEY` / `CODE_TOKEN_ENCRYPTION_KEY`
  are outside this flow (rotate those keys separately; the command reports them as `skipped_explicit_key`).
  `METRICS_TOKEN`, `ALERT_WEBHOOK_SECRET`: replace and redeploy (no overlap window).
* **Security-event monitoring**: failed/denied audited events are counted in
  `aiagent_security_events_total`, summarised at `/admin/ops/security-events`, and alert via `security_denials`.
* **Dependency reporting**: `scripts/dependency_report.py` (Python + npm → Markdown/JSON; a scanner that
  did not run is an error, never "clean"). Python is audited from the exact locks only:
  `requirements.lock` (production scope) and `requirements-dev.lock` (development scope), transitive pins
  included, with `pip-audit --disable-pip --no-deps`. A missing/malformed lock or a locked package the
  scanner skipped is a scanner error (exit 2); `requirements*.txt` is never a scan source.
* **Audit integrity**: `audit_seals` chains HMAC-authenticated digests of audit rows (sealed every 5 min,
  rows younger than 2 min wait). `/admin/ops/audit-integrity` re-verifies; `audit_integrity` alerts at page
  severity on any modification, deletion, insertion inside a sealed range, or forged/removed seal.
  Limits: rows newer than the last seal are not yet protected; an attacker holding `APP_SECRET_KEY` can
  re-seal -- ship audit logs to write-once storage for stronger guarantees.

## 11. Cost operations

`GET /admin/ops/costs`: today/month-to-date, per day, per model (the model actually billed), top users,
top organizations (conversation → project → workspace → organization; personal usage is never attributed
to an org). Budget alerts as in §3. Metrics: `aiagent_provider_cost_usd_{today,month}`.

## 12. Organization billing enforcement

`UsageMeterService.ensure_org_available` enforces the **billed organization's** plan hard limits for
`sandbox_seconds`, `storage_bytes`, `api_requests` (and `agent_runs` via the existing quota path), on top of the
per-user plan limits: sandbox create (API + code exec), file upload (project's org), API-key requests
(every billed org the key owner belongs to). Unbilled orgs and plans without a limit are unrestricted.
Measurement matches what `org_usage` displays (consolidated across current members), so the number on the
billing page is the number enforced.

## Prerequisites to go live (not done by the repository)

1. Apply migration `c2a4e6f8b1d3` (`docker compose run --rm migrate`) -- adds 3 tables, nothing altered.
2. Set `METRICS_TOKEN`, `ALERT_WEBHOOK_URL`/`SECRET`, `BACKUP_STATUS_FILE`; run Prometheus/Grafana/Alertmanager.
3. Generate the backup key, schedule `scripts/backup.sh`, perform one `restore.sh verify`.
4. In GitHub: `production`/`staging` Environments with required reviewers, `DEPLOY_ENABLED`, deploy secrets, enable Dependabot/CodeQL.
5. `CREATE EXTENSION pg_stat_statements;` (prod overlay already preloads it; requires a Postgres restart once).
6. To use queue isolation: add `docker-compose.scale.yml`, set `SCALE_OVERLAY=1`.

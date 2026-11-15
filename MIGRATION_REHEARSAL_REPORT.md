# Production Database Migration Rehearsal — Report

## Status: BLOCKED — rehearsal not performed (2026-11-15)

No production database and no production backup is available, so the
rehearsal was stopped before any restore or migration was run. The
development database was **not** substituted. The
`Production DB migration rehearsed` item in `DEPLOYMENT_GATE.md` §5 stays
**OPEN**.

Nothing was restored, migrated, downgraded, created or dropped. All commands
below were read-only.

## 1. Blocker

A production rehearsal needs a recent backup of the production database (or
an isolated production-like copy). Neither exists on this host or is
referenced by the repository:

- `.env` has `ENVIRONMENT=development`; `DATABASE_URL` points at the Compose
  service `postgres`, database `aiagent`. This is the development host's live
  database, not production.
- The PostgreSQL container `ai-agent-platform-postgres-1` (PostgreSQL 16.15,
  volume `ai-agent-platform_postgres_data`) holds only `aiagent` (10 MB),
  `aiagent_test` (10 MB) and `postgres`.
- The only backups are three `pg_dump -Fc` dumps in
  `/home/ali/Desktop/AI-Agent-Platform-final/backups/`, all taken from that
  development `aiagent` database on 2026-11-14.
- No production or staging host, connection string, or off-host backup
  location is documented in `DEPLOYMENT.md`, `DEPLOYMENT_GATE.md`,
  `ARCHITECTURE.md`, `docker-compose.yml` or `.env.example`.
  `DEPLOYMENT_GATE.md` and `CLAUDE.md` §17 describe every verification so far
  as "development host only".

To unblock, one of the following is needed:

1. A `pg_dump -Fc` backup of the real production database (with checksum),
   placed outside the Docker build context, e.g. in `../backups/`.
2. If no production deployment exists yet: an explicit decision that the
   development-host `aiagent` database is the rehearsal target. The result
   would then be recorded as a development-host rehearsal, not as production
   readiness.

## 2. What was inspected (read-only)

### Alembic chain (static, from `app/database/migrations/versions/`)

18 revisions, one root, one head, linear:

```
3cb700e60365 → 7e122bca3557 → 832c372cd152 → 1fb0ff7f4b27 → ea9f6752de2b
→ cfa7980ea15b → 22f4fb538a56 → 0243361a036e → 23050e5a2dcb → 87d7b7836dcd
→ 04bbce1cafd7 → cb7169dfb163 (no-op) → 8a7b3c2d1e5f → b7c41e9a2d63
→ d4e5f6a7b8c9 → e8f9a0b1c2d3 → f3e4d5c6b7a8 → a9c1e7d4b2f6 (head)
```

`alembic` itself was not executed in this session; the chain above is read
from the `revision` / `down_revision` lines of each file.

### Development database state

```
docker exec ai-agent-platform-postgres-1 psql -U aiagent -d aiagent -Atc \
  "select version_num from alembic_version"
→ a9c1e7d4b2f6
```

Already at head. Approximate row counts (`pg_stat_user_tables.n_live_tup`):
users 59, conversations 81, messages 396, executions 46,
execution_events 173, outbox 52, refresh_tokens 130, sandboxes 6,
usage_records 5.

### Existing backups (development database only)

| File | Size | SHA-256 matches `.sha256` |
|---|---|---|
| `aiagent_pre_f3e4d5c6b7a8_20261114_125131.dump` | 111,793 B | yes |
| `aiagent_pre_a9c1e7d4b2f6_reconcile_20261114_200720.dump` | 121,938 B | yes |
| `aiagent_pre_nodeverify_cleanup_20261114_212856.dump` | 136,992 B | yes |

Checked with `sha256sum` against each sidecar file. The dumps were not
restored in this session.

### Documented backup / restore / rollback procedure

- Backup: `DEPLOYMENT.md`, "Database backups before migrations" —
  `pg_dump -Fc` to `../backups/aiagent_pre_<revision>_<timestamp>.dump`
  (mode 600), validated by restoring into a scratch database on the same
  server and comparing per-table row counts.
- Migration commands: `DEPLOYMENT.md` §5 (`alembic current`, `upgrade head`,
  `check`; `downgrade base` is marked destructive, dev/test only).
- Rollback: there is **no written step-by-step rollback or restore runbook**.
  The documents only carry cautions: prefer upgrade over downgrade, and
  `8a7b3c2d1e5f`'s downgrade restores `outbox.message_id NOT NULL`, so
  sandbox-only outbox rows must be drained first. A rehearsal has no
  documented recovery procedure to verify until one is written.

## 3. Not done

| Step | Result |
|---|---|
| Restore a production backup into an isolated database | Not done — no production backup |
| Run the full migration chain | Not done |
| Verify final revision, schema, constraints, indexes, app compatibility | Not done |
| Verify rollback / recovery procedure | Not done — also no documented procedure |
| Duration measurements | None |

## 4. Remaining blockers

1. No production database or production backup is available.
2. No documented rollback / restore runbook exists to rehearse.
3. Existing evidence (`DEPLOYMENT_GATE.md` §5: upgrade / downgrade / `check`
   on real PostgreSQL, 590 tests on `aiagent_test`) covers the development
   host only and is not a production rehearsal.

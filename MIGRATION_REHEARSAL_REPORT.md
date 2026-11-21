# Production Database Migration Rehearsal — Report

## Status: BLOCKED — production rehearsal not performed (2026-11-15; development-host drill 2026-11-21, §6)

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

## 5. Constraint-name drift on the development `aiagent` database (2026-11-21)

Read-only comparison of `pg_constraint` between the deployed development
database `aiagent` (at revision `a0b4c3d5e6f7`) and a migration-built
database (`aiagent_e2e`, at head `c18a2e4f6b8d`).

Finding: several pre-Alembic tables on `aiagent` carry PostgreSQL default
constraint names (`<table>_<col>_check`, `_fkey`, `_key`, `_pkey`) where
migration-built databases carry the canonical `ck_/fk_/uq_` names. The four
CHECK constraints concerned are:

| Live name | Canonical name | Definition |
|---|---|---|
| `project_members_role_check` | `ck_project_members_role` | identical |
| `workspace_members_role_check` | `ck_workspace_members_role` | identical |
| `sandboxes_status_check` | `ck_sandboxes_status` | identical |
| `sandbox_events_event_type_check` | `ck_sandbox_events_event_type` | identical |

(`sandboxes_runtime_check` was the fifth; `c9e3f5a7b1d2` already drops it
under either name — commit `b3ff166`.) FK/unique/PK default names on
`conversations`, `execution_events`, `executions`, `outbox`,
`project_members`, `sandbox_events` and `workspace_members` differ in the
same way, also with identical definitions.

Decision: **no rename migration.** Rationale:
- Enforcement is identical; names have no runtime effect (the ORM never
  references constraint names at runtime).
- No existing or pending migration (`a0b4c3d5e6f7 -> c18a2e4f6b8d`, 23
  revisions) drops or alters any of these by name. Every `drop_constraint`
  on the pending upgrade path targets a name `aiagent` already has
  (`ck_workflow_runs_trigger`, `ck_workflow_runs_status`, `ck_memories_kind`)
  or is the `sandboxes` runtime check handled by `b3ff166`.
- A rename migration would take `ACCESS EXCLUSIVE` locks on live tables for
  a cosmetic change.

Rule for future migrations: any migration that drops or alters one of the
constraints listed above must use the `c9e3f5a7b1d2` pattern
(`DROP CONSTRAINT IF EXISTS <canonical>` and `IF EXISTS <default name>`),
and should be rehearsed on a restored copy of the deployed database.

## 6. Development-host backup / restore / rollback drill (2026-11-21)

Not a production rehearsal: the blocker in §1 still stands. Every backup in
`../backups` was restored into a disposable PostgreSQL server (separate
container, internal network, tmpfs). The stack's `postgres` service and the
`aiagent` database were not connected to.

- All 5 dumps match their sha256 values and restore cleanly. The newest,
  `aiagent_pre_platform_completion_20261115_224016.dump`, is at `c5d2a8f1e39b`,
  which is **older than the deployed `a0b4c3d5e6f7`**. No backup of the current
  deployed state exists. Its `.sha256` sidecar names the path
  `backups/<file>`, so `scripts/restore.sh` correctly refuses it (the hash
  itself matches). It is also mode 664, not 600. The backups were left
  unchanged.
- The pending chain `a0b4c3d5e6f7 → c18a2e4f6b8d` (22 revisions) upgrades in
  about 1 s and downgrades back. Core data was identical after the
  upgrade/downgrade/re-upgrade cycle. Seeded rows proved that downgrades
  destroy feature data permanently.
- A failed or lock-timed-out upgrade rolls the whole chain back (single
  transaction). The deployed `a0b4c3d5e6f7` API image works against the head
  schema.

Procedure, per-migration downgrade risks and full evidence:
`docs/DATABASE_RECOVERY_RUNBOOK.md`.

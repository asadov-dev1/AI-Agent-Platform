# Database Backup, Restore and Migration Rollback Runbook

Scope: the PostgreSQL database and the `file_data` volume of the Compose
deployment. Redis is ephemeral and is never restored (`ARCHITECTURE.md`,
"durable vs ephemeral").

Each step is marked:

- **[TESTED]**: executed against disposable databases (§8) or, where noted,
  verified against the live database on 2026-12-29 (§10).
- **[UNTESTED]**: written down but not executed. Rehearse it before relying
  on it.

The live database was backed up (encrypted and verified), its backup was
restored into a scratch database and files archive verification was exercised
on 2026-12-29; the **live database/volume was not overwritten** (see §10).
Steps that describe destructive rollback, downgrade, cut-over or production
restore remain rehearsal-only until needed and approved.

Conventions used below (live development-host values on 2026-12-29):

```
DC="docker compose --env-file .env -f docker-compose.yml -f docker-compose.prod.yml"
BK=/home/ali/aiagent-backups         # off the Docker build context; copy off-host
export BACKUP_KEY_FILE=/home/ali/.config/aiagent/backup.key   # mode 600; offline copy still pending
```

---

## 1. Rollback policy (read first)

| Situation | Action | Database downgrade? |
|---|---|---|
| `alembic upgrade` fails or hits its lock timeout | Nothing to undo. The whole run is one transaction and rolls back to the starting revision. Old code keeps serving. Fix the cause and retry. **[TESTED]** | No |
| Migration succeeded, new code is unhealthy | Roll back the **images** (`scripts/deploy.sh` does this automatically). The previous release runs against the new schema. **[TESTED for the `a0b4c3d5e6f7` image]** | No |
| New code wrote wrong data / data is corrupted | Stop writers. Restore the pre-migration backup into a **new** database (§4). Decide on cut-over (§6). Writes made after the backup are lost unless they are replayed. | No. Restore instead. |
| A specific schema change must be removed | Write a **new forward migration**. | No |
| `alembic downgrade` | Last resort only, with owner approval, after §5 has been checked for every revision crossed. Most downgrades in the pending chain **destroy data permanently**. | Yes, and it destroys data |

There is **no rollback guarantee from `alembic downgrade`**. A downgrade
followed by a re-upgrade does **not** restore the dropped data. This was
proven on a drill copy (§8, D-seed).

## 2. Pre-migration checks

Run these in order. Stop at the first failure.

1. Release and image to deploy are known. Check the migration head shipped in
   the new code: `.venv/bin/alembic heads`. Exactly one head
   (`c18a2e4f6b8d` at the time of writing). **[TESTED]**
2. Deployed revision **[UNTESTED against production]**:
   `$DC exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "select version_num from alembic_version"'`.
   Record it as `LIVE_REV`. List what will run:
   `.venv/bin/alembic history -r "$LIVE_REV":head`. **[TESTED]**
3. Static safety screen of the pending files. Gate findings in pending
   migrations are classified in §5.3: `.venv/bin/python scripts/migration_gate.py <files>`. **[TESTED]**
4. Configuration preflight: `scripts/deploy.sh --env-file .env.production --dry-run`. **[UNTESTED here]**
5. No long-running transactions on the tables the migration locks.
   `lock_timeout` defaults to 10 s (`MIGRATION_LOCK_TIMEOUT_MS`), so a blocked
   migration fails cleanly instead of queueing:
   `select pid, now()-xact_start, state, left(query,80) from pg_stat_activity where xact_start < now() - interval '1 minute';`
   **[UNTESTED against production]**
6. Disk: free space ≥ 2 × database size plus the backup size. **[UNTESTED]**
7. Rehearse on a copy of the backup taken in §3:
   `scripts/restore_drill.sh "$BK/aiagent_<ts>" --live-revision "$LIVE_REV" --downgrade-cycle`.
   Must print `restore drill PASSED`. **[TESTED]**

## 3. Backup creation and verification

```
BACKUP_KEY_FILE=$BACKUP_KEY_FILE scripts/backup.sh "$BK"          # [TESTED: scratch source]
BACKUP_KEY_FILE=$BACKUP_KEY_FILE scripts/restore.sh verify "$BK/aiagent_<ts>"   # [TESTED]
```

- `backup.sh` streams `pg_dump -Fc` through AES-256-GCM. The plaintext never
  reaches disk. It authenticates the stream, reads the dump's TOC, writes a
  `.sha256` and a manifest (which includes `alembic_version`), and updates
  `backup_status.json` only after all of that succeeds. Retention keeps at
  least `BACKUP_MIN_KEEP` sets.
- A backup counts as verified only when `restore.sh verify` (or
  `restore_drill.sh`) has **restored it**. A readable TOC alone does not
  prove the backup is usable.
- Confirm that the manifest's `alembic_version` equals `LIVE_REV`. A backup
  taken at an older revision is not a valid pre-migration backup.
- Copy the set off-host. The key is stored separately from the backups.
- `scripts/deploy.sh --backup` runs `backup.sh` as its step 3. **[UNTESTED here]**
- Hand-made dumps (`pg_dump -Fc > x.dump` plus `sha256sum`) must write the
  sidecar with the **bare file name**. `restore.sh` runs `sha256sum -c` from
  the backup directory and fails closed on any other path (§8, T1).

## 4. Restore procedure

`restore.sh` cannot overwrite: `database` refuses an existing name and `files`
refuses a non-empty directory. Since 2026-11-21 both modes are staged and
atomic (§4.1): a failed or interrupted run never leaves anything under the
target name.

1. Stop writers **[UNTESTED]**: `$DC stop api worker worker-jobs worker-control worker-billing beat sandbox-worker`.
2. Restore into a new database **[TESTED]**:
   `scripts/restore.sh database "$BK/aiagent_<ts>" aiagent_restored_<yyyymmdd>`
   (with `DB_EXEC` left at its default, `docker compose exec -T postgres`).
3. Check completeness **[TESTED]**. Before 2026-11-21 a restore killed
   mid-stream left all 17 tables and an `alembic_version` row but **zero
   foreign keys** (§8, T7). The restore now runs in one transaction
   (`pg_restore --single-transaction`) inside a staging database, so that
   state can no longer be promoted. Still compare the restored objects with the
   dump TOC (FK constraint and index counts must match);
   `scripts/restore_drill.sh` automates this.
4. On failure **[TESTED, tests/integration/test_restore_script.py]**:
   `restore.sh database` exits non-zero, the target database does not exist,
   and the staging database has been dropped. Rerun the same command.
5. Revision: `select version_num from aiagent_restored_<yyyymmdd>.alembic_version`
   must equal the manifest's revision. If the release being run is newer,
   `alembic upgrade head` against the restored database (§5). Every existing
   backup upgraded to head cleanly (§8, D6). **[TESTED]**
6. Files **[TESTED on disposable data; not yet on a live volume]**:
   `scripts/restore.sh files "$BK/aiagent_<ts>" /new/dir`, then
   `scripts/restore.sh check-files aiagent_restored_<yyyymmdd> /new/dir`: every
   `project_files` row must have its blob with matching size and sha256
   (orphan blobs are reported, not fatal). Load the directory into a fresh
   volume only after `check-files` exits 0. With S3 storage, files have their
   own versioning or backup policy.

### 4.1 Interrupted or failed restores

How `restore.sh` guarantees it never leaves a partial restore under the target
name, and never drops anything it did not create:

| Stage | What happens on failure, SIGINT, SIGTERM or SIGHUP |
|---|---|
| checksum | Nothing created. |
| `CREATE DATABASE aiagent_restore_stage_<12 hex>` | Name is random; if it exists, CREATE fails and the run does not own it. Nothing dropped. |
| `COMMENT ... 'aiagent-restore-stage:<token>'` | Stage dropped (our CREATE succeeded and it is still unmarked). |
| `pg_restore --single-transaction` into the stage | Stage dropped with `DROP DATABASE ... WITH (FORCE)`, which also ends the server-side `pg_restore` that keeps running in the container after its client is killed. |
| `ALTER DATABASE stage RENAME TO target` | Atomic. On failure the stage is dropped and the target does not exist. |
| files: listing / member policy / extraction | Only the `mktemp` directory `<parent>/.restore_stage.XXXXXXXX` is removed. The target is created by a single `mv` at the end. |

Cleanup drops a staging database only if this run's `CREATE` succeeded **and**
its comment still carries this run's token. If the marker was changed, it
prints `NOT dropped` and leaves it.

SIGKILL, OOM kill or host crash skip cleanup. Recovery:

```bash
scripts/restore.sh stale                                   # lists aiagent_restore_stage_* and their markers
scripts/restore.sh drop-stale aiagent_restore_stage_<hex>  # refuses: wrong prefix, missing/mismatched marker, active connections
find <parent-of-target> -maxdepth 1 -name '.restore_stage.*'   # inspect, then remove by exact path
```

A staging database without a marker (killed between `CREATE` and `COMMENT`)
is refused by `drop-stale`. Check that no restore is running, then drop it by
exact name. Then rerun the original command; reruns are deterministic because
the target name was never created.

Archive safety: `files` refuses archives with symlinks, hard links, devices,
absolute paths or `..` components, and sets blob permissions to 0600 and
directories to 0700.

7. Cut over (§6).

## 5. Migration execution

```
$DC run --rm migrate          # = python -m alembic upgrade head   [UNTESTED with production compose]
```

On a disposable restored copy, `.venv/bin/alembic upgrade head` with
`DATABASE_URL` pointing at the copy was **[TESTED]** (§8).

### 5.1 Failure handling

- **Any error inside the run**: the whole run rolls back. `env.py` uses one
  transaction for all revisions, not one per migration. A failure at step 4
  of 22 left the database at the starting revision with step 1's column
  absent. **[TESTED, §8 F1]**
- **Lock timeout** (`LockNotAvailable`): same rollback. Find the blocker in
  `pg_stat_activity` and retry; a retry after the lock is released succeeds.
  **[TESTED, §8 F2/F3]** Do not set `MIGRATION_LOCK_TIMEOUT_MS=0` on
  production.
- **Process killed or connection lost mid-run**: PostgreSQL aborts the open
  transaction, which has the same effect as above. **[UNTESTED]** Check
  `alembic_version` before retrying.

### 5.2 `alembic check` on a deployed database

On a database derived from the deployed one, `alembic check` **fails** with
exactly 8 operations: remove/add of the same unique constraints on
`execution_events (execution_id, sequence)`, `project_members (project_id, user_id)`,
`sandbox_events (sandbox_id, sequence)` and `workspace_members (workspace_id, user_id)`.
This is the documented constraint-name drift (`MIGRATION_REHEARSAL_REPORT.md`
§5): the definitions are identical, only the names differ. Treat any **other**
reported operation as a real schema difference and stop. **[TESTED]**

### 5.3 Pending chain `a0b4c3d5e6f7 → c18a2e4f6b8d` (22 revisions)

Upgrade cost on the development-sized copy: about 1 s in total. Production
size is unknown. Lock-taking upgrade operations found by
`scripts/migration_gate.py`:

- Non-concurrent `CREATE INDEX` on existing tables, which blocks writes to
  that table while the index builds:
  - `memories` ×3 (`a7c1`)
  - `tool_approvals` (`b1c5`)
  - `project_files` and `refresh_tokens` (`b2d1`)
  - `workflows` ×3 (`b8d2`)
  - `workflow_runs` (`c2d6`)
  - `audit_logs` and `workspaces` (`f7c9`)

  `refresh_tokens` and `audit_logs` are on the login and audit paths. Measure
  their size first.
- Upgrade-side `drop_constraint` (`a7c1`, `b8d2`, `c2d6`, `d3e7`) and raw
  `DROP CONSTRAINT IF EXISTS` (`c9e3`) drop and recreate CHECK constraints to
  **widen** them. No data is removed. The new CHECK scans the table under an
  exclusive lock.
- Column additions are nullable or have server defaults. `alter_column` only
  **relaxes** NOT NULL (`b1c5`, `c2d6`).

### 5.4 Downgrade risk, migration by migration

Every downgrade in the chain has a body; none is empty. Each one ran
successfully on a drill copy whose feature tables were empty (§8). "Data loss"
below means permanent loss, and re-upgrading does not bring the data back.

| # | Revision | Downgrade does | Data loss / external effect |
|---|---|---|---|
| 1 | `b1c5d4e6f7a8` | `DELETE FROM tool_approvals WHERE execution_id IS NULL`; restores NOT NULL | Workflow-run approvals deleted |
| 2 | `c2d6e5f7a8b9` | `DELETE FROM workflow_runs WHERE trigger='goal'` (cascades to `tool_approvals`); drops 5 goal columns; restores `workflow_id` NOT NULL | Goal runs deleted **[proven, D-seed]** |
| 3 | `d3e7f6a8b9c0` | `UPDATE` planned/paused runs to `cancelled`; drops `config`, `attempt`, `pause_requested` | Run state rewritten |
| 4 | `e4f8a7b9c0d1` | Drops `research_*` (3 tables) | Research sessions, sources and claims |
| 5 | `f5a9c3d7e1b2` | Drops `code_*` (9 tables) | Encrypted git tokens in `code_connections` deleted; the tokens stay valid at the git provider (revoke them there) |
| 6 | `a7c1d9e2b4f6` | Drops 8 memory/KG tables and 11 `memories` columns; rewrites kind `decision`/`episode` to `note` | Memory versions, KG and scopes lost; kind rewritten **[proven, D-seed]** |
| 7 | `b8d2e4f6a1c3` | `DELETE` runs with trigger webhook/event/chain; drops workflow trigger columns | Runs deleted; external callers' workflow webhook URLs stop working |
| 8 | `c9e3f5a7b1d2` | Drops `browser_*`; `DELETE FROM sandboxes WHERE runtime='browser'` (cascades to `sandbox_events` and `outbox`) | Browser history lost. Running browser containers lose their DB row (assumption, not verified: the orphan reaper then treats them as orphans) |
| 9 | `d1a4b6c8e0f2` | Drops monitors, goals, notification prefs, held notifications (6 tables) | Undelivered held notifications lost |
| 10 | `e2b5c7d9f1a3` | Drops `media_assets`, `media_preferences` | Stored media objects become unreferenced in storage |
| 11 | `a1c0d1e2f3a4` | Drops `devices` | Push tokens and device registrations lost |
| 12 | `b2d1e4f5a6c7` | Drops `sync_tombstones`, triggers and function, `refresh_tokens.device_id`, `project_files.upload_key` | Clients lose delete-sync (full resync needed); device-bound session binding lost |
| 13 | `c3e5f7a9b1d2` | Drops `api_keys` | Every developer API key stops working **[proven, D-seed]** |
| 14 | `d4f6a8b0c2e3` | Drops webhook endpoints and deliveries | Pending deliveries lost; subscribers stop receiving |
| 15 | `e5a7c9b1d3f4` | Drops 8 marketplace tables | Listings, installs, reviews, integration credentials |
| 16 | `f7c9e1a3b5d6` | Drops 9 org tables, **including `user_mfa` and `sso_identities`**; drops `workspaces.organization_id`/`visibility` and `audit_logs.organization_id` | **Security regression: MFA enrollment silently removed.** Audit org attribution lost |
| 17 | `a8d2f4b6c9e1` | Drops `organizations.deleted_at`/`purged_at` | Purge lifecycle state lost |
| 18 | `b9e2a4c6d8f0` | Drops 11 billing tables | **Invoices, payments, subscriptions, webhook inbox lost. Provider-side subscriptions keep billing.** Financial records must be exported first |
| 19 | `c2a4e6f8b1d3` | Drops alert rules/events and `audit_seals` | Audit tamper-evidence seals lost (`audit_logs` itself untouched) |
| 20 | `a16b2c4d6e8f` | Drops `autonomous_projects` | Project state and budgets |
| 21 | `b17e3a5c7d9f` | Drops extension pairings and connections | Paired browser extensions stop working |
| 22 | `c18a2e4f6b8d` | Drops 8 email-notification columns | Verified email addresses lost |

Downgrading to before #16 or #18 is **not acceptable on a database with real
users or payments**, whatever the technical reason. Restore a backup instead.

## 6. Rollback decision points

1. **Migration failed**: nothing to roll back (§5.1). Keep old code running.
2. **New release unhealthy after migration**: image rollback (`deploy.sh` does
   it automatically; manual: re-up the snapshot images listed in
   `.deploy/prev-*`). Database stays at head. The previous image was verified
   against the head schema: `/ready`, register, login, five list endpoints,
   a conversation create, and an ORM load of every row of 30 models
   (§8, A2). **[TESTED for the `a0b4c3d5e6f7` image only]** Repeat this check
   for any other previous image.
3. **Data damage**: decide the cut-over target with the owner. Both options
   lose something:
   - restore the pre-migration backup (loses writes since the backup), or
   - repair forward with a new migration or script (keeps the writes).

   Cut-over **[UNTESTED]**: stop services, point `DATABASE_URL` at
   `aiagent_restored_<yyyymmdd>`, start services, run §7. Keep the old
   database untouched until the incident is closed.
4. **Downgrade**: only if 1–3 are impossible, with written owner approval,
   after exporting the tables in §5.4 for every revision crossed, and after
   rehearsing on `scripts/restore_drill.sh … --downgrade-cycle`.

## 7. Post-migration validation

- `select version_num from alembic_version` = the single head. **[TESTED]**
- `alembic check` reports only the 8 known drift operations (§5.2). **[TESTED]**
- Row counts of every pre-existing table did not drop.
  `restore_drill.sh` compares exact `count(*)` per table. **[TESTED]**
- `GET /ready` returns 200 with `database: ok`, `redis: ok`. **[TESTED on a
  drill API container]**
- Smoke test: login, list conversations, workspaces, memories, workflows and
  notifications; create a conversation. **[TESTED on a drill API container]**
- Ops checks: `GET /api/v1/admin/ops/summary`, then
  `POST /api/v1/admin/ops/alerts/evaluate`. **[UNTESTED]**
- Take a fresh backup at the new revision and verify it (§3).

## 8. Evidence (2026-11-21, development host)

Isolation: a dedicated `postgres` container (`ai-agent-platform-postgres:16-pgvector`
image) on an `--internal` Docker network, tmpfs data, no published port, and
`../backups` mounted **read-only**. The stack's `postgres` service and the
`aiagent` database were not connected to. All drill containers and networks
were removed afterwards.

| ID | Test | Result |
|---|---|---|
| — | `sha256sum` of all 5 dumps in `../backups` | All match their recorded hashes |
| R | Restore all 5 dumps with `pg_restore --exit-on-error` | All rc 0. Revisions: `e8f9a0b1c2d3`, `f3e4d5c6b7a8`, `a9c1e7d4b2f6` ×2, `c5d2a8f1e39b` |
| M | Newest dump (`c5d2a8f1e39b`) → `a0b4c3d5e6f7` → head | 22 steps, 0.92–0.96 s; content fingerprint of users/conversations/messages/executions/workspaces identical before and after |
| D | Downgrade head → `a0b4c3d5e6f7`, re-upgrade | 22 steps each, fingerprint identical (feature tables were empty) |
| D-seed | Seed a goal run, a `decision` memory and an API key at head, then downgrade | Goal run deleted, memory kind became `note`, `api_keys` dropped; after re-upgrade: 0 API keys, kind still `note` |
| D6 | Every dump → head | All rc 0, 26–29 steps, user counts unchanged |
| A1 | HEAD code: ORM load of 99 mapped classes on a restored + migrated copy | 99 ok, 0 failed |
| A2 | Live API image (code at `a0b4c3d5e6f7`) against the head schema | `/ready` 200; register 201, login 200, 5 list endpoints 200, create 201; 30/30 models load; no errors logged |
| T1 | `restore.sh verify` on the newest dump with its original sidecar | Fails closed, rc 1: sidecar path is `backups/<name>`, not `<name>` |
| T1b/T2 | `restore.sh verify` (corrected-sidecar copy; previous dump) | rc 0, scratch database dropped |
| T3 | Bit-flipped dump | Checksum fails, rc 1 |
| T4 | Truncated dump with a regenerated checksum | `pg_restore` "end of file", rc 1, no leftover database |
| T5/T6/T8 | `restore.sh database`: truncated / existing name / invalid name | rc 1 (partial target left; fixed 2026-11-21, see §4.1) / rc 1 refused / rc 2 |
| T7 | SIGKILL `pg_restore` mid-stream | 17 tables and `alembic_version` present, **0 FKs**: the partial restore looks complete |
| E | `backup.sh` (encrypted, scratch source) ×3 with retention 0 days, min keep 2 | Oldest set pruned; `restore.sh verify` rc 0; wrong key rc 1 (authentication failed); no key rc 2 |
| F1 | Pre-created conflicting table so step 4 fails | rc 1, revision still `a0b4c3d5e6f7`, step-1 column absent |
| F2/F3 | Lock held on `tool_approvals`, `MIGRATION_LOCK_TIMEOUT_MS=2000` | `LockNotAvailable` after 2.6 s, revision unchanged; retry succeeded |
| S | `scripts/restore_drill.sh`: newest dump `--live-revision a0b4c3d5e6f7 --downgrade-cycle`; encrypted set; oldest dump | PASSED. Wrong key, truncated dump and the bad-sidecar original each FAIL, rc 1; nothing left behind |

Not covered: production data volume and timings, the `file_data` restore,
production Compose `migrate` service, cut-over, and image rollback of any
image other than the `a0b4c3d5e6f7` build.

## 9. Full data recovery drill: database + uploaded files (2026-11-21, development host)

`scripts/full_recovery_drill.sh` (disposable infrastructure only; exit 0):

| Step | Result |
|---|---|
| Throwaway source PostgreSQL at head `c18a2e4f6b8d`, seeded by `scripts/drill_seed.py` (ORM + `LocalFileStorage`): 20 users, 20 projects, 60 files (0 B to 70 KB, random binary) in a throwaway `<id>_file_data` volume | PASS |
| Real `scripts/backup.sh`, encrypted with a throwaway key | PASS: `.dump.enc` + `.files.tar.gz.enc` + sidecars + manifest |
| `scripts/restore_drill.sh`: restore DB, TOC match (202 FK, 168 indexes), no invalid indexes/constraints | PASS |
| `restore.sh files` + `check-files` | PASS: rows=60 problems=0 orphan_blobs=0 |
| Restored modes | PASS: files 0600, directories 0700 |
| Loaded into a fresh volume (chown 1000:1000), every blob read by `LocalFileStorage` in `ai-agent-platform-api:latest` as uid 1000, `--network none --read-only --cap-drop ALL` | PASS: rows=60 bad=0 |
| a. files archive sidecar mismatch | drill fails: `checksum FAILED` (required) |
| b. blob deleted from the volume before backup | drill fails: `MISSING <key>` (required) |
| c. blob corrupted, same size | drill fails: `CHECKSUM <key>` (required) |
| Interrupted file restore (SIGTERM while decrypting) | `test_encrypted_set_interrupted_during_extraction`: rc 143, no target, no staging dir |
| Cleanup | 0 drill containers, 0 drill volumes left |

Not covered (in the 2026-11-21 rehearsal): the live `file_data` volume and
live database were **not** backed up or restored. S3 storage is not covered.
The app-level read uses the storage layer, not the authenticated HTTP download
endpoint.

## 10. Live production backup verification (2026-12-29, development host)

Production key `key_id` = `4070f16c90fc3b49`; backup directory
`/home/ali/aiagent-backups` (outside the build context), mounted read-only at
`/var/lib/ai-agent/backups` in `api` and `worker`. `BACKUP_STATUS_FILE` points
at the status JSON there. A user crontab runs `scripts/backup.sh` nightly at
03:15 local time, and `scripts/deploy.sh --backup` takes a verified backup
before every rollout.

| Step | Result |
|---|---|
| Encrypted backup sets created (`aiagent_20261229T074643Z`, `...074658Z`, pre-deploy `...074730Z`) | PASS — `backup.sh` reported `encrypted=true, verified=true, alembic=d7f9b1c3e5a8` |
| Live status visible to API and worker through read-only mount | PASS — `configured=true, verified=true, encrypted=true`, artifacts present |
| `scripts/restore.sh verify` on the live backup | PASS — 113 tables, 79 users; staging database dropped |
| `scripts/restore.sh files` into a temporary directory | PASS — 2 files restored; temp dir removed |
| Live migration revision | PASS — `alembic_version = d7f9b1c3e5a8` (single head) |
| Live database overwrite / production restore cut-over | NOT TESTED — intentionally not attempted |
| Old unencrypted dumps in `../backups/` | Retired with `shred -u`; unrelated sibling directories left untouched |

The historical pending-chain notes in §2/§5.3/§5.4 describe the
`a0b4c3d5e6f7 → c18a2e4f6b8d` chain from 2026-11-21. The live database is now
at head `d7f9b1c3e5a8`; apply the same failure/rollback rules to any future
migrations and take a fresh verified backup first.

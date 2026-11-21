# Release Readiness Report

Date: 2026-11-21 · Branch `main` · Evidence commits `5d181fc` … `bd76ff3`
Feature freeze in effect: only reliability, security, recovery, integration and
release-readiness work happened in this campaign.

## Verdict

**NOT PRODUCTION-READY.** Disposable-environment verification is now broad and
passing. But the release has never run in the production environment, the
production database size is unknown, no production backup key exists, the
repository has no remote (so CI has never run), and the deployed images predate
several fixes. The blockers are listed at the end in priority order.

Status legend: **PASS** = executed, passed, and the evidence is below.
**FAIL** = executed and failed (open). **BLOCKED** = cannot proceed without an
approval or a missing prerequisite. **NOT TESTED** = not executed.

Every result below is from the development host, using disposable databases,
containers and keys. No live database was backed up, migrated, restored or
modified. Live containers were not restarted (the host reboot at 12:32 UTC
happened between sessions, not through this work).

---

## 1. Backup and restore hardening: PASS

| Item | Status | Evidence |
|---|---|---|
| Restore into a randomly named staging DB, `pg_restore --single-transaction`, atomic `RENAME` to the target | PASS | `5d181fc` |
| Drop only DBs this run created **and** that still carry its marker; `WITH (FORCE)` ends the orphaned server-side `pg_restore` | PASS | as above |
| Files: checksum first, member policy (no links, devices, absolute or `..` paths), staging dir, single `mv`, 0600/0700 | PASS | as above |
| SIGINT/SIGTERM/SIGHUP during long pipelines handled immediately | PASS | as above |
| Recovery from SIGKILL / crash: `stale`, `drop-stale` (marker + no connections) | PASS | runbook §4.1 |
| Regression tests at each stage | PASS | `pytest tests/integration/test_restore_script.py`: 25 passed; the previous script fails 18 |

## 2. Full data recovery: PASS (disposable data only)

`scripts/full_recovery_drill.sh` (exit 0): source DB at head with 60 files in a
throwaway `file_data` volume → real `backup.sh` (encrypted) → restore → TOC match
(202 FK, 168 indexes) → `check-files` rows=60 problems=0 → 0600/0700 →
`LocalFileStorage` reads every blob as uid 1000 in the API image. The negative
cases fail for the expected reason: archive checksum mismatch, missing blob,
same-size corruption. Interrupted file restore: test (rc 143, nothing left).
Commits `7e57799`, re-run after `cb7c45f`.
**NOT TESTED:** the live `file_data` volume and S3 storage.

## 3. Migration rehearsal: PASS (synthetic data at the live revision)

`scripts/migration_rehearsal/rehearse.sh` at 10k / 100k / 1M rows (all exit 0):
live revision `a0b4c3d5e6f7` → head `c18a2e4f6b8d` (22 revisions) in one
transaction. Head reached; no table lost rows; no invalid indexes or
unvalidated constraints; `pg_dump -s` identical to a from-empty head;
`alembic check` clean; 99 ORM models selectable; backfills correct.
SIGKILL and `pg_terminate_backend` mid-chain: schema byte-identical, locks
released within 0.2 s, rerun OK. `MIGRATION_REHEARSAL_REPORT.md` §7, commit `4da1124`.
**NOT TESTED:** a copy of production data (none available), production storage I/O.

## 4. Migration performance and locking: PASS (measured); action needed

| rows (memories / refresh_tokens / audit_logs) | chain | `a7c1d9e2b4f6` | worst blocked write |
|---|---|---|---|
| 10k | 1.1 s | 0.2 s | 0.6 s |
| 100k | 3.0 s | 1.9 s | 2.4 s |
| 1M | 31.6 s | 23.3 s | **31.0 s** |

Because the chain is one transaction, `memories`, `workspaces`, `sandboxes`,
`workflow_runs` and `tool_approvals` stay write-blocked until the final commit;
the last two are also read-blocked. Above about 200k `memories` rows, deploy in a
maintenance window with writers stopped. No migration history or constraint
names were changed.

## 5. Application rollback and recovery: PASS (disposable)

`scripts/rollback_drill/rollback_drill.sh` (exit 0, commit `f3b44df`), comparing
the deployed image `ai-agent-platform-api:latest` (head `a0b4c3d5e6f7`) with the
HEAD candidate:

| Step | Status |
|---|---|
| Candidate migrates the deployed-revision DB, serves with the **same env file** (config/secret compatible) | PASS |
| Data, files and **access tokens** carry across versions in both directions | PASS |
| **Image rollback without downgrade:** the deployed image serves the head-schema DB (login, refresh rotation and replay, uploads, conversations, new registrations) | PASS |
| **Restore rollback:** pre-release backup → new DB + volume → deployed image serves it; post-backup writes absent (expected loss window) | PASS |
| Older image `rollback-20261115-pre-c5d2a8f1e39b` (head `a9c1e7d4b2f6`) | NOT TESTED |
| Workers / beat / sandbox-worker on rollback | NOT TESTED (API only) |

The first run **found a release blocker, now fixed:** the candidate image could
not start (Python 3.12 import crash, `4f20daa`); see §12.

## 6. Backup encryption and key lifecycle: PASS (design + mechanism); BLOCKED (production key)

`docs/BACKUP_KEY_LIFECYCLE.md`: provisioning (two custodians, secret manager,
two offline copies), access restrictions, rotation (including compromise),
recovery, key loss. Mechanism: `backup_crypt keyid`, with `key_id` in each
manifest and `restore.sh` refusing a mismatched key (rc 2) before decrypting
(`cb7c45f`, tests pass).
**BLOCKED:** generating and storing a production key needs your approval and
named custodians.
**Finding:** several existing live backups in `../backups/` are **unencrypted and
group-readable** (e.g. `aiagent_pre_platform_completion_20261115_224016.dump`,
mode 664). Not changed.

## 7. Sandbox C4 verification: PASS (development host, HEAD candidate image)

`scripts/c4_worker_verify.sh` (exit 0, 26 PASS; `c3f44ef`, `87e5246`), run through the real
worker → socket proxy → `node:20-slim` path:

| Check | Status |
|---|---|
| Node in a worker-launched sandbox: uid/gid 1000, all capability sets 0, NoNewPrivs 1, Seccomp 2, rootfs/workspace EROFS, exec EACCES, no network | PASS |
| **Host-side** `/proc/<pid>/attr/{current,apparmor/current}` of the live Node process = `docker-sandbox (enforce)` | PASS |
| Real timeout: `timed_out`, event, container and workspace removed | PASS |
| Reaper removes a deliberately abandoned container; spares an active job, another deployment's same-id container, and an unrelated container | PASS |
| **Defect found and fixed:** the reaper was not deployment-scoped (could remove another deployment's containers) | PASS (`0548c58`) |
| Deployed `sandbox-worker` image (unscoped reaper until redeployed) | NOT TESTED |
| Adversarial escape testing; loaded policy vs. repository text; browser runtime | NOT TESTED |

No AppArmor, kernel or host-service change was made.

## 8. Runtime reliability: PASS (with a host risk open)

| Item | Status |
|---|---|
| Worker SIGKILL mid-job: redelivery starts no duplicate; reaper fails the row, removes the container, then the workspace after 300 s + grace | PASS |
| Reaper Docker-CLI timeouts (8 passes) root-caused to host Docker stalls under memory pressure; fail-closed (earlier commit `fc887ba`) | PASS (diagnosis) |
| Celery missed heartbeats / swap at 3.5 of 4 GiB | **OPEN**: host resources; no change without approval |

## 9. Cross-platform integration

| Client | Status | Evidence |
|---|---|---|
| Web (production build) — 14 Playwright specs against the isolated API | PASS | 14/14 |
| PWA / offline cache unit tests | PASS (automated) | vitest 166/166 |
| Desktop (Electron shell, Chromium sandbox on) against the isolated web | PASS (real launch) | 7/7 checks |
| Desktop installers (AppImage/deb present in `clients/desktop/dist`, dated before this work) | NOT TESTED (not rebuilt or installed) |
| Android | **BLOCKED**: Capacitor 7 needs JDK 21; host has 17. Unit tests 3/3 only. No device/emulator |
| iOS | NOT TESTED (no macOS/Xcode) |
| Browser extension | PASS (automated, 19/19); NOT TESTED in a real browser |
| Python SDK, CLI, MCP | PASS: 37 unit, real-HTTP E2E; auth, typed errors, outage + reconnect on the isolated stack 8/8 |
| TypeScript SDK | PASS: 11 unit + real-HTTP E2E |

Nothing was published or distributed.

## 10. Frontend release polish: PASS

- Model/agent selector flicker: root cause (catalog effect re-ran on every token
  refresh and remounted the selects), fixed with a regression test (`a847352`).
- Page sweep, signed in, 24 pages × desktop + mobile: **0** console errors, page
  errors, failed requests, 5xx, unexpected 4xx, overflows or error boundaries
  (self-test proves it reports findings). The palette was unchanged and no
  redesign was done.
- `npm run lint` failed after an E2E production build (it linted `.next-e2e`): fixed (`bd76ff3`).

## 11. Operations and monitoring: PASS (isolated); gaps closed

| Item | Status |
|---|---|
| All 22 admin write routes: anonymous 401, ordinary user 403, before any work | PASS (`b05b2ca`) |
| Ops alert evaluation, thresholds, cooldowns, acknowledge, via API on the test DB | PASS (84 tests) |
| **Gap closed:** unset `BACKUP_STATUS_FILE` silently disabled backup alerting (the live stack's state); now an alert in production | PASS (`f1f920b`) |
| **Gap closed:** reaper failures only in logs; new `sandbox_reaper_stale` rule fed by a per-pass Redis record | PASS (`f1f920b`) |
| Live alert delivery channels (email/push) end to end | NOT TESTED |
| Live stack: `BACKUP_STATUS_FILE` unset, no scheduled `backup.sh` | **OPEN** |

## 12. Quality gates (final code, `bd76ff3`)

| Gate | Command | Result |
|---|---|---|
| Backend, Python 3.14 (host venv) | `. scripts/testenv.sh; .venv/bin/python -m pytest tests migration_tests -q` | 1667 passed, exit 0 |
| Backend, **Python 3.12** (runtime images) | Dockerfile `test` target, repo mounted read-only, same isolated DB/Redis | 1632 passed, 35 skipped (Docker-CLI tests; run on host), exit 0 |
| Frontend types | `npx tsc --noEmit -p .` | exit 0 |
| Frontend lint | `npm run lint` | exit 0 (0 errors) |
| Frontend unit | `npx vitest run` | 166 passed |
| Frontend E2E (production build) | `E2E_API_URL=http://127.0.0.1:8110 PLAYWRIGHT_PROD=1 npx playwright test` | 14 passed |
| Annotation-shadowing guard | `python scripts/check_class_shadowing.py` | clean |

**Process finding:** every earlier local verification ran on Python 3.14, which
hid an import crash that made every 3.12 image fail to start (`4f20daa`). The
repository has **no git remote**, so CI (pinned to 3.12) has never run on these
commits.

---

## Prioritised release blockers

1. **CI has never run.** No remote is configured. Push to a private remote and get
   `ci.yml` / `security.yml` green on Python 3.12 before any release. (Needs your
   decision on where to host.)
2. **Production migration not rehearsed on production data.** Measure production
   row counts first (read-only `pg_class`). Above about 200k `memories` rows, plan a
   maintenance window (writers stopped). Needs approval.
3. **No production backup key / no encrypted, scheduled, monitored live backups.**
   Provision the key per `docs/BACKUP_KEY_LIFECYCLE.md`, schedule `backup.sh`, and set
   `BACKUP_STATUS_FILE`. Needs approval.
4. **Existing live backups are unencrypted and group-readable** (`../backups/`).
   Restrict permissions or move them to protected storage. Needs approval.
5. **Deployed images predate the fixes:** the reaper is not deployment-scoped, and
   there is no reaper or backup-unconfigured alerting. The 3.12 import fix matters
   for any new build. Build, then deploy via `scripts/deploy.sh` in a window. Needs
   approval.
6. **Host memory pressure** (swap about 3.5/4 GiB during Docker stalls and Celery
   heartbeat misses). Needs a host decision.
7. **Mobile builds unverified:** JDK 21 is missing for Android and there is no iOS
   toolchain. No device testing.
8. C4 scope is the development host and the candidate image only. Any production
   host must repeat `scripts/c4_worker_verify.sh` after loading the profile there.

## Commands to reproduce (all disposable / isolated)

```bash
.venv/bin/python -m pytest tests/integration/test_restore_script.py -q   # with scripts/testenv.sh
scripts/full_recovery_drill.sh
scripts/migration_rehearsal/rehearse.sh 1000000 --per-step --interrupt
scripts/rollback_drill/rollback_drill.sh
scripts/c4_worker_verify.sh --image ai-agent-platform-api:drill-<app-commit>
scripts/e2e_stack.sh up && scripts/e2e_stack.sh seed
  (cd frontend && E2E_API_URL=http://127.0.0.1:8110 PLAYWRIGHT_PROD=1 npx playwright test)
  .venv/bin/python scripts/sdk_reconnect_check.py http://127.0.0.1:8110
scripts/e2e_stack.sh down
```

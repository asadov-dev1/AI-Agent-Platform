# Release Readiness Report

Date: 2026-11-21, updated 2026-11-22, 2026-11-24 (§17, §18), 2026-11-28 (§19) and
2026-12-29 (§20) · Branch `main` · Evidence commits `5d181fc` … `043c266`;
§14 release candidate `884b6f4`; §20 final deployed commit `f5e9151`
(platform commit `cba8db5`, CI workflow fix `00a8c5a`, report `7467fd7`,
vulnerability fixes `f5e9151`)
Feature freeze in effect: only reliability, security, recovery, integration and
release-readiness work happened in this campaign.

## Verdict

**DEPLOYED ON THE DEVELOPMENT HOST; NOT YET READY FOR PUBLIC PRODUCTION LAUNCH.**
The production overlay is running on the development host from committed
revision `f5e9151` (migration head `d7f9b1c3e5a8`), with encrypted verified
backups, restore verification and the repository pushed to GitHub
(`asadov-dev1/AI-Agent-Platform`) where hosted CI is active. The historical
blockers 1–5 from 2026-11-21 are closed on this host (see §20). The remaining
blockers are external/owner actions listed at the end of §20: public HTTPS
origin and production frontend, live Stripe credentials, alert webhook
delivery, offline backup-key custody, signed/store client builds, hosted CI
green on all jobs, and verification on any new host.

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
**Finding:** all existing live backups in `../backups/` are **unencrypted**, and one
dump is mode 664. Full inventory and remediation plan in §13.5. Nothing was changed.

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
| Desktop installers | Linux deb: PASS after fix (§13.3); AppImage, Windows, macOS: see §13.3 |
| Android | **BLOCKED**: Capacitor 7 needs JDK 21; host has 17. Unit tests 3/3 only. No device/emulator |
| iOS | NOT TESTED (no macOS/Xcode) |
| Browser extension | Chrome: PASS in a real browser (28/28); **Firefox: FAIL** (API blocked by CORS), see §13.2 |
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

## 13. Final campaign (2026-11-21/22)

Every run used disposable resources only: throwaway containers, the isolated
`aiagent_e2e` API on 127.0.0.1:8110, throwaway users and temporary browser
profiles. Nothing was pushed, published, deployed or restarted.
**The host rebooted twice during the campaign.** Neither reboot was triggered by
this work (journal boot `-1` ended without a clean shutdown at 00:10 on 2026-11-22;
see §13.6).

### 13.1 Python 3.12 CI readiness: PASS (local reproduction); coverage gap open

`scripts/ci_local_backend.sh` (`043c266`) runs the `backend` job of `ci.yml`:
`pgvector/pgvector:0.8.0-pg16` (the CI service image) and `redis:7-alpine` on an
`--internal` Docker network, CI's placeholder env (never `.env`), and the repo
mounted read-only into the Dockerfile `test` target (Python 3.12.15). Exit 0:

| Step | Result |
|---|---|
| `ruff check --isolated --select E9,F63,F7 app tests scripts` (ruff 0.16.9) | All checks passed |
| `bash -n` on `scripts/*.sh deploy/*.sh` | exit 0 |
| `migration_gate.py --since bd76ff3` | 0 files screened, ok |
| `alembic upgrade head && alembic check && alembic downgrade -4 && alembic upgrade head` | exit 0 |
| `pytest tests migration_tests` | **1632 passed, 35 skipped**, 375 s |

The 35 skips: all are **environment-dependent**; none is obsolete. They are re-run
on the host (`. scripts/testenv.sh; pytest <the 5 files>`): **61 passed, 0 skipped**.

| Tests | Count | Skip reason in the container | In GitHub CI as written |
|---|---|---|---|
| `test_restore_script.py` | 25 | no Docker CLI → image `ai-agent-platform-postgres:16-pgvector` not found | **would skip: the image is built only in the separate `images` job** |
| `test_sandbox_node_runtime.py` | 7 | `node:20-slim` not present (tests never pull) | **would skip** |
| `test_sandbox_orphan_reaper.py` (real-docker case) | 1 | no docker / `alpine` | **would skip** |
| `test_ts_sdk_e2e.py` | 1 | needs node + built `sdks/typescript` | **would skip** (SDK not built in the job) |
| `test_apparmor_deployment.py` (systemd-analyze) | 1 | no systemd-analyze | runs on ubuntu-latest |

**Coverage gap:** about 34 tests would skip silently in hosted CI. `ci.yml` was
**not** changed: the Node sandbox tests need the `docker-sandbox` AppArmor
profile, which a hosted runner does not have, and a CI change cannot be checked
here without a remote. Proposed (needs approval and a remote to verify): build
the postgres image, pre-pull `node:20-slim`/`alpine`, build the TS SDK, and run
with `-rs` so every skip is visible. Frontend, secrets-scan and images jobs were
not reproduced (frontend gates already PASS in §12; gitleaks and trivy are not
installed here). **NOT TESTED** on GitHub.

### 13.2 Real browser extension verification

Built with `cd extension && npm run build` (unit tests 20/20 after the fix).

**Chrome: PASS.** `node extension/scripts/verify_chrome.mjs http://127.0.0.1:8110` →
**28/28** on Chromium **156.0.8078.4** (Playwright `channel: chromium`; branded
Google Chrome 156.0.8078.47 ignores `--load-extension`). Verified: MV3 worker
loads; the shipped manifest has no static host permissions; device pairing →
user approval → key redeemed into `chrome.storage.local`, never rendered; host
access for exactly the typed origin, none for others; a non-granted origin's
page can't be read without a gesture; the redaction preview removes the card
number and API key; confirm → background → `POST /extension/actions` → the
server stores only redacted text; side panel conversation thread + tasks; an
unreachable platform shows an error banner and keeps the key; sign-out revokes
on the server (old key → 401) and clears locally; a revoked key → 401 → key
forgotten, banner persists.
*Deviation:* headless automation cannot click Chromium's native permission bubble.
The run therefore used a temporary copy that differs **only** by pre-granting the
one loopback origin in `host_permissions`.
**Defect found and fixed (`6d5b294`):** `load()` never returned `lastResult`, so the
side panel showed **no** background errors or revocation notice. A regression test
fails without the fix.
The 28/28 run predates removing a debug line from the harness. It was not re-run
after the reboot.

**Firefox: FAIL.** `.venv/bin/python extension/scripts/verify_firefox.py
http://127.0.0.1:8110` on Firefox **159.0** (snap, WebDriver BiDi, temporary add-on):
7 checks pass, 1 fails. Passing: install, no static host permissions,
`sidebar_action`, local redaction preview, side panel disconnected state.
**Failing: the extension cannot reach the API.** Firefox applies CORS to the
extension page. The API log shows the preflight
`OPTIONS /api/v1/extension/pairing → 400`, and a plain `fetch` gets
`NetworkError`. The backend's CORS allowlist contains no extension origin, and
Firefox `moz-extension://` origins are random per install. Chrome works because
it bypasses CORS when the extension holds host permission.
**Fix needs a security decision (not made):** for example, a CORS rule scoped to
the extension's Bearer-only routes that allows `^moz-extension://[0-9a-f-]{36}$`
with `allow_credentials=False`.
Blocked by this failure (**NOT TESTED** on Firefox): key redemption, submit, side
panel data, sign-out, 401 handling.
**NOT TESTED on both browsers:** a native context-menu click (automation cannot
open browser menus), the permission prompt UI itself, and the real side-panel
container (the panel document was loaded in a tab).

### 13.3 Desktop release artifacts

| Item | Status | Evidence |
|---|---|---|
| Linux build (electron 33.4.11, electron-builder 25.1.8) | PASS | deb + AppImage built for v0.1.0/v0.1.1 (verification builds, removed afterwards) |
| Clean install on Ubuntu 22.04 (disposable container) | **FAIL → fixed** | deb `Depends` lacked `libgbm1`, `libasound2`, so the app could not start. Fixed in `0a8f71e`; rebuilt deb shows 0 unresolved libraries |
| Launch (release config `https://chat.invalid.example`) | PASS | renderer target at that URL via the devtools endpoint (`--no-sandbox` in the container) |
| Upgrade 0.1.0 → 0.1.1 in place | PASS | dpkg upgrade; `~/.config/AI Agent Platform` data preserved |
| No auto-updater exists | finding | updates are package replacement only |
| Uninstall (`apt purge`) | PASS | `/opt`, `/usr/bin` link, `.desktop` file and alternatives removed; per-user `~/.config` remains (expected) |
| Sign-in inside the **packaged** app | PASS (§14.2) | packaged builds refuse `http` origins by design. A loopback test needs an https test origin with a trusted cert. Sign-in in the unpackaged shell: PASS (§9) |
| AppImage launch | PASS with `--no-sandbox`; FAIL without (§14.2) | the 60 s timeout is explained in §14.2 |
| v0.1.1 deb with default xz compression | PASS on retry (§14.2); earlier FAIL (environment) | `fpm` killed with exit null while host swap was 3.8/4 GiB; it built with `-c.deb.compression=gz` |
| Windows (nsis) | BLOCKED | no `wine`/`mono` on the host. Needs a Windows runner (or wine) and a code-signing certificate |
| macOS (dmg) | BLOCKED | needs macOS with Xcode, an Apple Developer ID and notarization |

### 13.4 Android: BLOCKED

Required JDK: **21 exactly as a minimum** (`sourceCompatibility/targetCompatibility
JavaVersion.VERSION_21` in `android/app/capacitor.build.gradle` and
`@capacitor/android`; AGP 8.7.2, Gradle 8.11.1). Host: only OpenJDK 17
(`/usr/lib/jvm/java-17-openjdk-amd64`); `~/.gradle/jdks` is empty; no `~/.jdks`.
The SDK is present (`~/android-sdk`: platforms 32–37, build-tools 35.0.0, a
system image).
Attempted without touching the host: `docker pull eclipse-temurin:21-jdk` for a
container build. **Failed twice** (`connection reset by peer` from the registry).
Minimal environment, no system change: (a) retry that image and run
`./gradlew assembleDebug` in it with the SDK mounted, or (b) unpack a Temurin 21
tarball into a user directory and set `JAVA_HOME` for that one command. iOS: NOT
TESTED (no macOS).

### 13.5 Backup security audit (read-only; nothing changed)

`../backups/` is `drwx------ ali:ali`. Group `ali` has no other members (the only
uid ≥ 1000 is `ali`). **No file is reachable by another host user today**, so the
exposure is latent. It becomes real if the directory mode changes, or if files
are copied with their modes.

| File | Bytes | Owner | Mode | Encrypted | SHA-256 (sidecar matches) |
|---|---|---|---|---|---|
| aiagent_pre_f3e4d5c6b7a8_20261114_125131.dump | 111793 | ali:ali | 600 | **no** (`PGDMP`) | b9d04e52…fa5ce0 ✓ |
| aiagent_pre_a9c1e7d4b2f6_reconcile_20261114_200720.dump | 121938 | ali:ali | 600 | **no** | 3ad8f464…f21981 ✓ |
| aiagent_pre_nodeverify_cleanup_20261114_212856.dump | 136992 | ali:ali | 600 | **no** | 38cf0cd3…8acfb ✓ |
| aiagent_pre_c5d2a8f1e39b_20261115_171707.dump | 136505 | ali:ali | 600 | **no** | 58b01d9b…87818 ✓ |
| aiagent_pre_platform_completion_20261115_224016.dump | 140172 | ali:ali | **664** | **no** | 73895833…e21b ✓ |
| 5 × `*.dump.sha256` | 112–162 | ali:ali | 664 | n/a (checksums) | — |
| `c4-scratch-tmpfs-20261114/` | 6 files, 152 KB | ali:ali | 644/664 | no; docs and source copies, no credentials found | — |
| `frontend-dotgit-backup-20261115/` | 47 files, 103 KB | ali:ali | 644/664 | no; a `.git` directory | — |

Remediation plan (needs approval; preserves recovery):
1. Restore-test each dump into a scratch DB and record the result. **Done (§14.3): all five PASS.**
2. `chmod 600` the 664 dump. `chmod -R go-rwx` the two directories (permissions only; contents unchanged).
3. After the production key exists (§6), write **encrypted copies** with
   `backup_crypt` beside the originals. Verify each copy decrypts and its checksum
   matches, then restore-test the copy.
4. Only then move the plaintext originals to protected offline storage, or destroy
   them, under a written retention decision.

### 13.6 Host resource pressure: OPEN (host decision); application contribution small

Evidence: during this campaign, swap reached **3.8 of 4 GiB** (desktop packaging
was killed) and **3.5 GiB** earlier. In boot `-1` there were **15** dockerd
health-check timeouts, 0 OOM kills and 0 hung-task reports. Journal timestamps
were written out of order (00:05 entries logged at 00:10), meaning the system
stalled. The journal ends at 00:10 without a shutdown sequence, then the host
rebooted at 00:12. Also logged: an NVMe **critical temperature warning** (smartd,
00:02:55) and KVM guests (image-garden qemu) running.
After the reboot, the 7 platform containers used about **430 MiB** in total.
Largest processes: Chrome (several at 0.4–0.6 GB), Telegram (0.57 GB), Claude
sessions (0.3–0.4 GB each).
Application contributors (small; changing the live stack needs approval):
- Base `docker-compose.yml` sets **no memory limits**; only the prod overlay does.
- Each worker healthcheck starts a full `celery inspect ping` Python process
  every **15 s** (two workers).
- ~~`CELERY_WORKER_CONCURRENCY` defaults to 8 prefork children per worker.~~ Corrected in §14.4: the pool is `threads`, so each worker is one process.

Recommendations: on the dev host, run with the prod overlay limits, raise the
healthcheck interval to 60 s, and apply memory limits (§14.4 compares the profiles). Reduce or stop the KVM
guests and large desktop apps during builds. Check the NVMe cooling. No swap,
kernel, Docker or service change was made.

### 13.7 Production deployment preparation (nothing built, pushed or restarted)

- Deployed app images were all built **2026-11-16 13:34–13:42 +05** (base commit
  `387aa19`). Since then: **102 commits**, 58 touching runtime inputs, **22
  migrations** (live `a0b4c3d5e6f7` → head `c18a2e4f6b8d`).
- **All five app images must be rebuilt** from the same Dockerfile `runtime`
  target: `api`, `worker`, `beat`, `sandbox-worker`, `migrate`
  (compose `ai-agent-platform-<service>:latest`; no explicit tag).
  `0548c58` (reaper scope) needs `sandbox-worker`. `f1f920b` (alerts) needs `api`,
  `worker` and `beat`. `4f20daa` (3.12 import crash) is needed by every image.
  `ai-agent-platform-postgres:16-pgvector`: `deploy/postgres` unchanged → no
  rebuild. `redis:7-alpine` and `tecnativa/docker-socket-proxy:v0.5.0` are pinned
  upstream images.
- **`a847352` is frontend-only.** The frontend is not in any compose file, so its
  deployment path must be confirmed separately (Next build with `NEXT_PUBLIC_API_URL`).
- **Traceability gap:** images carry no `org.opencontainers.image.revision`
  label. Tag release images with the commit (for example `:043c266`) and not only `:latest`.
- Env: 21 keys added to `.env.example` since the deployed build are absent from
  the live `.env`. The rollback drill (§5) showed the candidate starts with the
  unchanged env file (defaults apply). Set explicitly: `SANDBOX_INSTANCE_ID`
  (unique per deployment sharing a Docker host), and `BACKUP_STATUS_FILE` plus a
  scheduled `backup.sh` (otherwise `f1f920b` raises the backup-unconfigured alert
  by design).
- Health dependencies: `migrate` waits for postgres and redis healthy; `api`,
  `worker`, `beat` and `sandbox-worker` wait for `migrate` to complete;
  `sandbox-worker` also waits for `docker-socket-proxy` healthy.

**Deployment sequence** (each step needs approval, in a maintenance window if
`memories` > ~200k rows, §4):
1. Read-only row counts (`pg_class`) on production.
2. Verified pre-deploy backup, encrypted with the production key (§6).
3. Load and verify the AppArmor profile on the target host
   (`scripts/c4_worker_verify.sh`).
4. `scripts/deploy.sh --env-file <prod env> --compose "-f docker-compose.yml -f docker-compose.prod.yml" --dry-run`, then the real run. It handles snapshot tags, build,
   migrate, API (`/ready`), workers, beat and sandbox-worker in turn, with
   automatic rollback.
5. Deploy the frontend build containing `a847352`.
6. Post-deploy checks: `/ready`, alembic at head, a reaper pass with the
   `sandbox_reaper_stale` alert clear, and a backup status file written.

**Rollback checklist:** `deploy.sh` snapshot tags exist before the build. Image
rollback without a DB downgrade was drilled (§5, API only). Workers, beat and
sandbox-worker rollback is NOT TESTED. Restore rollback from the pre-deploy backup
was drilled (§5). Writes made after the backup are lost by design. Keep the
previous frontend build for a revert.

---

## 14. Continuation campaign (2026-11-22, release candidate `884b6f4`)

All work below is disposable: scratch output under the gitignored `.release/`,
throwaway containers and networks (removed afterwards), and the isolated
`aiagent_e2e` database. Nothing was pushed, deployed or restarted, and no
`:latest` tag was changed. Host memory was tight throughout (swap 2.6 → 4.0 of
4 GiB), so all steps ran one at a time.

### 14.1 Release images: PASS (build, labels, runtime); FAIL (bit-for-bit reproducibility)

`scripts/build_release_images.sh 884b6f4 0.1.1` → exit 0 (72 s, warm cache).

| Check | Result |
|---|---|
| Five tags `ai-agent-platform-{api,worker,beat,sandbox-worker,migrate}:884b6f4` | PASS: one image ID for all five (Dockerfile `runtime` target) |
| OCI labels | PASS: `revision=884b6f456a18…`, `version=0.1.1`, `title=ai-agent-platform`; `BUILD_COMMIT` env matches |
| Runtime target | PASS: `USER appuser` (uid/gid 1000), Python 3.12.15, no `.env` and no `tests/` in the image, 416 MB |
| App imports on 3.12 | PASS: `import app.main` and the Celery app (dummy env, `--network none --read-only`); 20 tasks registered |
| Migrations in image | PASS: 45 revision files, single head `c18a2e4f6b8d` |
| `--no-cache` rebuild (`OUT_DIR=.release/verify/images-884b6f4-nocache`) | exit 0 (5 min). App tree hash identical (`4b394839…`); dpkg set identical (`2c42f88e…`) |
| Same pip set across builds | **FAIL**: `wcwidth 0.9.4 → 0.9.5`. `requirements.txt` pins 23 top-level packages but not their transitive dependencies, so builds made on different days can install different code. Image IDs differ (`6d835cf0…` vs `a5b5e427…`; expected, since timestamps differ) |

Proposed fix (needs approval, not applied): commit a full lock or constraints file
(for example `requirements.lock` from `pip freeze` of the build, used with `pip
install -c`), regenerate it on purpose, and have `build_release_images.sh` fail when
two builds' `pip_freeze_sha256` differ. The tags now point at the `--no-cache`
build `a5b5e427…`; the first build was removed. Images are local only.

### 14.2 Desktop (Linux) on an HTTPS test origin

Test setup: v0.1.0 and v0.1.1 built from `git archive 884b6f4` in
`.release/verify/desk-*`, with `AI_AGENT_APP_URL=https://app.test:8443`. The
frontend is a release build from `scripts/frontend_release_build.sh 884b6f4
https://api.test:8444` (its lint and unit tests passed). A disposable CA signed
`app.test`/`api.test`. The CA was trusted only in the container user's NSS
database. socat inside the container terminated TLS and forwarded to an isolated
API (127.0.0.1:8111, DB `aiagent_e2e`, CORS `https://app.test:8443`) and to
`next start` (127.0.0.1:3101). Sign-in was driven over CDP
(`.release/verify/run/cdp_signin.mjs`) with a fresh disposable user (id 103 in
`aiagent_e2e`). The container was `ubuntu:22.04` with host networking and a
2 GiB memory limit.

| Item | Status | Evidence |
|---|---|---|
| electron-builder 25.1.8, AppImage + deb, both versions | PASS | 1 m 24 s each, peak RSS 1.06 GB |
| deb with default **xz** compression | **PASS** (was FAIL/environment in §13.3) | built without the `gz` workaround |
| deb clean install (apt resolves `Depends` on bare 22.04) | PASS | 0 unresolved libs; `chrome-sandbox` 4755 root; `.desktop` file installed |
| Packaged-app sign-in over HTTPS (deb 0.1.0) | **PASS** (was NOT TESTED) | landed on `https://app.test:8443/chat` and stayed there 3 s |
| Upgrade 0.1.0 → 0.1.1, user data kept | PASS | `Unpacking (0.1.1) over (0.1.0)`. 7/7 hashes (Cookies, Local Storage, marker file) unchanged. Sign-in on 0.1.1: PASS |
| Session restore after relaunch | expected / NOT TESTED with a keyring | with no Secret Service, `safeStorage` is unavailable and `main.js` refuses to store tokens in plaintext, so the user signs in again. Restore with a real keyring is untested |
| Clean shutdown (SIGTERM) | PASS | AppImage: exit 0, no leftover processes or zombies, FUSE mount released. deb: all processes gone 106 ms after SIGTERM, no crash entries |
| Uninstall (`apt purge`) | PASS | `/opt/AI Agent Platform`, `/usr/bin` link, `.desktop` file and alternatives removed; `~/.config/ai-agent-platform-desktop` stays (expected) |
| AppImage launch and sign-in (`--no-sandbox`) | **PASS** (was NOT TESTED) | real FUSE mount (`fuse.app.AppImage`, ro, nosuid); devtools ready in about 1 s; HTTPS sign-in PASS; 6 processes, 581 MB RSS |
| AppImage launch **without** `--no-sandbox` | **FAIL** | `FATAL: The SUID sandbox helper binary was found, but is not configured correctly … chrome-sandbox … 4755`. The nosuid FUSE mount cannot hold a setuid helper, and the container blocks user namespaces. This host has `kernel.apparmor_restrict_unprivileged_userns=1` (Ubuntu 24.04+ default), so the same abort is **expected on such desktops** (inferred; not run on the host). Do not ship `--no-sandbox` as a default. Options: ship the deb as the Ubuntu artifact, or add an AppArmor `userns` profile in a deb, or drop AppImage |

**Why the earlier 60 s AppImage timeout happened** (reproduced; every failure is fast,
none is silent):
no `/dev/fuse` or libfuse2 → exit 1 immediately (`AppImages require FUSE to run`);
missing GTK/NSS/ALSA → exit 127 (`libgtk-3.so.0 … not found`; AppImages use the
host's desktop libraries); no X display → exit 139 (`Missing X server or
$DISPLAY`). In each case no devtools endpoint ever appears, so a harness that waits
for one spins until its 60 s limit. The AppImage was never hung. With FUSE, the
desktop libraries and Xvfb present, it starts in about 1 s.

### 14.3 Existing backups: restore-tested individually: PASS

Originals in `../backups/` were only read: each dump was streamed over stdin into
a disposable `ai-agent-platform-postgres:16-pgvector` container (`--network none`,
1 GiB limit, label `purpose=backup-restore-test`). Each dump went into its own
database (`rt1`…`rt5`) with `pg_restore --exit-on-error --single-transaction`.
Afterwards, name, size, mode and mtime of all five files were unchanged
(`stat` diff empty). The containers and network were removed. **No chmod, move or
copy of the originals was made** (the §13.5 permission remediation is still
pending approval).

| Dump | SHA-256 sidecar | pg_dump | Restore | Alembic in dump | Tables / FKs | Rows (dump COPY = DB) |
|---|---|---|---|---|---|---|
| pre_f3e4d5c6b7a8_20261114_125131 | OK | 16.15, 157 TOC | rc 0 | `e8f9a0b1c2d3` | 16 / 23 | 981, 0 mismatches |
| pre_a9c1e7d4b2f6_reconcile_20261114_200720 | OK | 16.15, 172 TOC | rc 0 | `f3e4d5c6b7a8` | 17 / 26 | 1010, 0 mismatches |
| pre_nodeverify_cleanup_20261114_212856 | OK | 16.15, 173 TOC | rc 0 | `a9c1e7d4b2f6` | 17 / 26 | 1095, 0 mismatches |
| pre_c5d2a8f1e39b_20261115_171707 | OK | 16.15, 173 TOC | rc 0 | `a9c1e7d4b2f6` | 17 / 26 | 1089, 0 mismatches |
| pre_platform_completion_20261115_224016 | OK¹ | 16.15, 175 TOC | rc 0 | `c5d2a8f1e39b` | 17 / 26 | 1165, 0 mismatches |

All five: 0 unvalidated constraints and 0 invalid indexes. Each "pre_X" dump sits
at the revision before X (a consistent chain).
¹ This sidecar stores the path `backups/<file>`, so `sha256sum -c` must run from
the parent directory. The hash itself (`73895833…e21b`) matches.

Forward compatibility: the newest dump, restored fresh, upgraded with the release
image `ai-agent-platform-migrate:884b6f4` → 26 migrations, head `c18a2e4f6b8d`,
about 3 s. 63 users kept; 100 tables; `vector` extension created; 0 invalid
constraints or indexes. A second `upgrade head` was a no-op. Scope: these are
small dev-host dumps (≤ 140 KB); they say nothing about production size or
timing (§4).

### 14.4 Resource measurements (nothing applied)

Live platform containers, idle, `docker stats` at 2026-11-22 ~14:20 UTC: worker
106 MiB, sandbox-worker 81, postgres 61, api 26, beat 16, redis 14,
docker-socket-proxy 14. **Total about 317 MiB.** None has a memory or CPU limit
(`HostConfig.Memory=0`).

**Correction to §13.6:** the live workers run `CELERY_WORKER_POOL=threads`
(`.env` and `.env.example`) with concurrency 8. That is **one process** (worker
RSS 92 MiB), not 8 prefork children. Concurrency adds threads, not processes, so
lowering it saves little memory.

Health-check overhead (measured by running the exact check command once inside
each worker, with `getrusage` on the child):

| Check | Interval | Wall | CPU per run | Peak RSS of the spawned process | Continuous cost |
|---|---|---|---|---|---|
| worker `celery inspect ping` | 15 s | 0.73 s (Docker log: 0.79–0.87 s) | 0.73 CPU-s | 77 MB | ≈ 0.049 core |
| sandbox-worker, same | 15 s | 0.75 s | 0.74 CPU-s | 77 MB | ≈ 0.049 core |
| api `urllib /health` | 10 s | 0.18 s | — | — | small |

The two worker checks together cost about **0.1 core continuously**, plus a
77 MB process every 7.5 s on average. At 60 s intervals that drops to about
0.025 core.

Compose alternatives (rendered with `docker compose … config`, not applied):

| Profile | Memory limits | Total limited | Worker hc interval |
|---|---|---|---|
| base `docker-compose.yml` (what runs today) | none | 0 (unbounded) | 15 s |
| base + `docker-compose.prod.yml` | api 1 GiB, worker 1 GiB, sandbox-worker 512 MiB, beat 256 MiB, postgres 2 GiB, redis 384 MiB | 5248 MiB | 15 s (overlay does not change it) |
| base + candidate dev override (validated from a scratch file, not committed) | api 512, worker 512 (conc 4), sandbox-worker 384, beat 128, postgres 512, redis 128 MiB | 2176 MiB | 60 s, start_period 30 s |

Recommendation (needs approval because it changes running services): on this
dev host, use the candidate dev limits (about 4× the observed idle footprint) and
a 60 s worker health-check interval. In production, keep the prod overlay but add
the 60 s interval there too. Raising the interval also slows unhealthy detection
(5 retries × 60 s = 5 min), so production should rely on the existing reaper and
alerting for faster signals. **NOT TESTED:** memory under real chat or sandbox
load, and OOM behaviour at these limits.

### 14.5 Android: BLOCKED (no usable JDK 21+ with jlink)

Search of user-local and existing toolchains (read-only): `~/.jdks`, `~/.gradle/jdks`
(empty), `~/.sdkman`, `/usr/lib/jvm` (OpenJDK 17.0.21.1 only), `~/.local/share/JetBrains`,
VS Code extensions, Docker images (no temurin/jdk image), and every `release`
file up to depth 9 on `/`. The only Java newer than 17 is **JetBrains Runtime 25.0.4.1**
bundled in the PyCharm snap (`/snap/pycharm/current/jbr`).

Attempt (disposable copy `.release/verify/mobile`, `cap sync android` with a loopback
dev origin, `sdk.dir=~/android-sdk`): `JAVA_HOME=/snap/pycharm/current/jbr ./gradlew
--no-daemon assembleDebug`. Gradle 8.11.1 started on JBR 25, then the build **failed**
at `:capacitor-android:compileDebugJavaWithJavac`: `Failed to transform
core-for-system-modules.jar … androidJdkImage`. AGP's JdkImageTransform needs
`jlink` and `jmods`; the JBR bundle has neither. Capacitor unit tests: 3 pass.
`docker pull eclipse-temurin:21-jdk` was retried: a 300 s attempt timed out, then a
25 min attempt timed out (rc 124) with layers still downloading. The image is not present.
No APK exists, so the emulator test did not run. **No AVD was created.** The existing
`booklife_api35` and `online_market_api35` AVDs were not touched or started.

Reproducible setup once a JDK is available (no host change):
1. Either finish `docker pull eclipse-temurin:21-jdk`, or unpack a Temurin 21 JDK
   tarball into a user directory (for example `~/.local/jdk-21`), and check the SHA-256 published with it.
2. `cd clients/mobile && AI_AGENT_APP_URL=http://localhost:3102 AI_AGENT_ALLOW_LOOPBACK=1 npx cap sync android`
   then `cd android && JAVA_HOME=~/.local/jdk-21 ./gradlew assembleDebug`.
3. Dedicated AVD in its own home: `ANDROID_AVD_HOME=$PWD/.release/verify/avd
   avdmanager create avd -n aiagent_api35 -k "system-images;android-35;default;x86_64"`,
   then `emulator -avd aiagent_api35 -no-window -no-snapshot -memory 1536 -port 5580`.
4. `adb -s emulator-5580 reverse tcp:3102 tcp:3102` and `tcp:8111 tcp:8111`. Serve
   `.release/verify/fe-loop` (already built: API `http://127.0.0.1:8111`) and the
   isolated API with CORS `http://localhost:3102`. Install the APK and sign in.
   Always pass `-s emulator-5580`, and never run `adb kill-server` (the adb server is shared).

iOS: NOT TESTED (no macOS).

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
4. **Existing live backups are unencrypted** (`../backups/`; one dump is mode 664,
   latent because the directory is 0700). Remediation plan in §13.5. Needs approval.
5. **Deployed images predate the fixes:** the reaper is not deployment-scoped, and
   there is no reaper or backup-unconfigured alerting. The 3.12 import fix matters
   for any new build. Build, then deploy via `scripts/deploy.sh` in a window. Needs
   approval.
6. **Host memory pressure** (swap about 3.5/4 GiB during Docker stalls and Celery
   heartbeat misses). Needs a host decision.
7. **Mobile builds unverified:** there is no JDK 21 with `jlink` (JBR 25 fails, and the Temurin pull timed out twice; §14.5),
   and there is no iOS toolchain. No device testing.
8. C4 scope is the development host and the candidate image only. Any production
   host must repeat `scripts/c4_worker_verify.sh` after loading the profile there.

9. **Firefox extension cannot reach the API** (CORS, §13.2). Needs a CORS policy decision.
10. **Hosted CI would silently skip about 34 Docker-dependent tests** (§13.1).
11. Windows/macOS installers: no toolchains or signing identities (§13.3). Packaged
    desktop sign-in is untested.
12. Host instability: an unclean stall and reboot, plus an NVMe temperature warning (§13.6).
13. ~~Python dependency builds are not reproducible~~ **Resolved** in `90f611a` (§15.1): full hash-pinned lock; two `--no-cache` builds install identical sets.
14. ~~AppImage aborts without `--no-sandbox`~~ **Resolved by decision** in `4f00237` (§15.2): the Linux release ships the `.deb` only; AppImage is unsupported/deferred (`docs/APPIMAGE_DEFERRED.md`).
15. ~~Four dependency advisories fail the gate (§16)~~ **Resolved** in `f95a2d6` and `1868c2d` (§17): python-jose/ecdsa replaced by PyJWT, pytest 9.2.0, next 16.4.6; scan exit 0 with 0 findings.

### Status summary (§14, 2026-11-22)

| Status | Items |
|---|---|
| PASS | release images build, labels, runtime and 3.12 imports; deb install, packaged HTTPS sign-in, upgrade with data kept, shutdown, purge; xz deb; AppImage launch and sign-in with `--no-sandbox` and clean shutdown; all 5 backups restore with integrity checks; newest backup upgrades to head; resource measurements |
| FAIL | pip set reproducibility (`wcwidth`); AppImage default sandbox launch; Android build with JBR 25 |
| BLOCKED | Android APK and emulator (JDK 21); iOS; Windows/macOS installers; production items 1–5 |
| NOT TESTED | keyring-backed session restore; memory under load and OOM at the proposed limits; AppImage launched directly on the host desktop |

## 15. Release blockers 13 and 14 (2026-11-22)

Local only: no push, deploy, image push or production DB access, and no host
changes. Scratch output is in the gitignored `.release/`.

### 15.1 Reproducible Python dependencies: PASS (commit `90f611a`)

Change: `requirements.lock` (83 pins), `requirements-dev.lock` (94),
`requirements-build.lock` (setuptools 84.2.1, wheel 0.48.0, packaging 26.3). Each pin
is exact and carries every published sha256. They were resolved by `pip-compile`
7.5.2 for Python 3.12 / linux/amd64 in `python:3.12-slim`, the only runtime the
images and CI use. The `.txt` files remain the inputs; regenerate with
`scripts/lock_python_deps.sh`. The Dockerfile, CI (`ci.yml`, both jobs) and
`scripts/build_release_images.sh` install only from the locks with
`--require-hashes --no-deps`, wheels only. The one exception is `http-ece`, which
is published only as an sdist. It builds from its hashed sdist against the locked
setuptools with `--no-build-isolation`.

| Check | Result | Evidence |
|---|---|---|
| Lock resolution repeatable | PASS | two separate `pip-compile` runs gave identical pins; `scripts/lock_python_deps.sh` → exit 0 |
| `scripts/check_python_lock.py` | PASS | `lock check OK: 83 prod pins, 94 dev pins, all hashed` |
| Regression tests | PASS | `.venv/bin/python -m pytest tests/unit/test_python_lock.py tests/unit/test_dependency_report.py -q` → 13 passed. Covers unpinned, unhashed, stale, duplicate, dev/prod disagreement and installed-set drift |
| Defect found by the new check | **FAIL → fixed before commit** | the first lock-based image lacked `packaging` (already in the builder's `/usr/local` via the build lock, so `--prefix` install skipped it). Fixed with `--ignore-installed`; a test now asserts the flag |
| Full backend suite on 3.12 with lock-built test image | PASS | `CI_TEST_IMAGE=ai-agent-platform-test:lock-check scripts/ci_local_backend.sh` → exit 0, **1652 passed, 35 skipped** (same Docker-CLI skips as before); `pip check` in the image: no broken requirements |
| Release build A: `scripts/build_release_images.sh 90f611a 0.1.2 --no-cache` | PASS (exit 0) | image `ab970ee2…`; lock check before build OK; `pip check` OK; installed set == lock |
| Release build B (same command, independent `--no-cache`) | PASS (exit 0) | image `16a7954a…`; same checks OK |
| A vs B resolved dependencies | **PASS: identical** | `pip_freeze_sha256` `2efcb624…` both; `pip-freeze.txt` diff empty (84 lines = 83 locked + base `pip`) |
| A vs B installed Python files | **PASS: identical** | sha256 over site-packages (6816 files, excluding `.pyc`, `RECORD`, `direct_url.json`) `141c67fb…` both |
| A vs B app tree / dpkg set | PASS: identical | `app_tree_sha256` `4b394839…`; `dpkg_sha256` `2c42f88e…` |
| Image IDs bit-identical | FAIL (expected, not a dependency issue) | IDs differ because of layer timestamps; not claimed |

Limits: the base image `python:3.12-slim` is pinned by tag, not by digest, so
its Python patch version, `pip` and Debian packages can still change between
builds on different days. The two builds above ran on the same day, so they do
not prove the apt set is stable over time. Platforms other than linux/amd64 and
Python versions other than 3.12 are NOT TESTED against the lock. Hosted CI has
still never run (blocker 1). ~~`dependency_report.py` still audits
`requirements.txt`, not the lock.~~ Resolved in §16.

### 15.2 Linux desktop: `.deb` only; AppImage unsupported/deferred (commit `4f00237`)

Decision: the Linux release ships the `.deb` only. AppImage is
**UNSUPPORTED/DEFERRED**. Not done: `--no-sandbox` (no default, no workaround),
any change to Electron `webPreferences` (`sandbox: true`,
`contextIsolation: true`, `nodeIntegration: false` unchanged), and any host
AppArmor change. The investigation notes and future options are in
`docs/APPIMAGE_DEFERRED.md`; §14.2 above is kept as evidence.

| Check | Result | Evidence |
|---|---|---|
| `build.linux.target` = `["deb"]` | PASS | `clients/desktop/package.json` |
| Desktop tests incl. new `test/release-config.test.js` | PASS | `cd clients/desktop && npm test` → 6/6 (target is deb only, no `no-sandbox` in packaging scripts or `main.js`, webPreferences unchanged) |
| `scripts/desktop_release_build.sh 4f00237 https://chat.invalid.example` | PASS (exit 0, 1 m 33 s) | clean worktree, `npm ci`, tests, `electron-builder --linux deb --publish never`; exactly one artifact `ai-agent-platform-desktop_0.1.0_amd64.deb`, sha256 `7d4175f4ed1e…`; postinst sets `chrome-sandbox` 4755; baked origin matches; `release.json` records `unsupported_targets: ["AppImage"]` |
| Docs no longer imply AppImage support | PASS | `clients/README.md` says deb only; AppImage is named only in `docs/APPIMAGE_DEFERRED.md`, the release script/test guards and this report |
| Install / packaged sign-in of this exact deb | NOT TESTED (re-run) | only the target list changed since the §14.2 deb PASS results (electron 33.4.11, builder 25.1.8 unchanged) |
| AppImage default launch | FAIL (unchanged, §14.2); deferred | not shipped |

Local note: `clients/desktop/dist/` (gitignored) still holds an untracked
2026-11-16 developer build, including `AI Agent Platform-0.1.0.AppImage`. It is not
a release artifact and was left untouched; delete it at your discretion.

### 15.3 Status summary for §15

| Status | Items |
|---|---|
| PASS | hashed full lock; lock check and tests; 3.12 suite (1652/35 skipped); two `--no-cache` builds with identical pip set, site-packages, app tree and dpkg set; deb-only release build with security checks; desktop tests 6/6 |
| FAIL | bit-identical image IDs (timestamps; expected); AppImage default launch (deferred, not shipped) |
| BLOCKED | none new |
| NOT TESTED | lock on non-amd64 or non-3.12; base-image drift over time (tag not digest-pinned); install and sign-in of the new deb; hosted CI |

## 16. Dependency vulnerability scan uses the locks (2026-11-22)

Local only: no dependency version changed, no lock regenerated, no push, deploy,
image push or host change.

Gap: `scripts/dependency_report.py` ran `pip-audit -r requirements.txt`. That
re-resolved the editable inputs against PyPI on the day of the scan instead of
auditing what the images install, and it never looked at development
dependencies. Callers are `ci.yml` (backend job) and `security.yml`
(scheduled report); both invoke the script, so neither needed changing.

Change (`scripts/dependency_report.py`): the Python scan sources are fixed to
`requirements.lock` (scope `production`) and `requirements-dev.lock` (scope
`development`). Each lock is parsed (every top-level `name==version` pin,
transitive included; names PEP 503-normalised; anything that is not an exact pin,
or a package pinned twice, is an error) and audited with
`pip-audit -r <lock> --disable-pip --no-deps`, so pip-audit audits exactly the
locked pins and resolves nothing. The pip-audit output is then checked against the
parsed lock: a locked package that was skipped, left out, or reported at a different
version becomes a scanner error. A missing or unreadable lock is also a scanner
error (exit 2). The script never falls back to `requirements*.txt`. A finding is
tagged `production` when the same pin is in the production lock and `development`
otherwise. Findings that appear in both locks are reported once. Report formats are
unchanged: same Markdown table, same JSON keys plus an added `scope` key on Python
findings. Severity and `--fail-on` handling are unchanged: pip-audit gives no
severity, so its findings are `unknown`, which counts as high.

| Check | Result | Evidence |
|---|---|---|
| Regression tests | PASS | `.venv/bin/python -m pytest tests/unit/test_dependency_report.py tests/unit/test_python_lock.py -q` → 26 passed (2 + 13 earlier, plus 11 new). New tests: transitive pins parsed and scanned; vulnerable transitive `starlette` detected at its locked version, scope `production`, fails `--fail-on high`; dev-only finding scoped `development`; command names only `.lock` files, with `--no-deps --disable-pip`; a deleted prod lock gives a scanner error and no `requirements.txt` fallback (a decoy `requirements.txt` sits in the fixture); package omitted by scanner → error; version mismatch → error; unpinned/duplicate/empty lock rejected; real locks parse, dev ⊇ prod; workflows call the script |
| Unit suite (with `scripts/testenv.sh`) | PASS | `.venv/bin/python -m pytest tests/unit -q` → 980 passed |
| CI lint gate | PASS | `ruff check --isolated --select E9,F63,F7 app tests scripts` → exit 0 |
| `scripts/check_python_lock.py` | PASS | `lock check OK: 83 prod pins, 94 dev pins, all hashed` (locks untouched) |
| Real scan, pip-audit 2.10.1 (scratch venv) | **exit 1 (findings)** | `python scripts/dependency_report.py --fail-on high`; no scanner errors, so all 83 + 94 pins were covered. Findings: `ecdsa` 0.19.2 PYSEC-2026-1325 (**transitive**, via python-jose; production; no fix version), `python-jose` 3.5.0 PYSEC-2026-4298 (production; no fix version), `pytest` 8.3.4 PYSEC-2026-1845 (**development**; fixed in 9.0.3), npm `next` 16.0.0–16.4.4 GHSA-2464-fhr4-w9xw critical (fixed in 16.4.6) |
| Old script, same day, for comparison | exit 1 | Re-resolved `requirements.txt`: found `ecdsa` twice and **missed the dev-scope `pytest` advisory**. It reported `ecdsa` only because that day's resolution matched the lock |

Open (not fixed here; this task changes no versions): the four advisories above
are real and fail the gate. `python-jose`/`ecdsa` have no fixed release; the
options are to replace the JWT library or to accept the risk with a documented
reason. `pytest` and `next` have fixed releases. Each needs its own task, with the
lock regenerated through `scripts/lock_python_deps.sh`.
Not tested: the new script on Python 3.12 / hosted CI (blocker 1). The tests ran on
the host venv (3.14) only, and the script uses only stdlib syntax that 3.10+ supports.

## 17. Security advisories and JWT library replacement (2026-11-24)

Commits: `f95a2d6` (backend, Python locks, tests), `1868c2d` (frontend).

### 17.1 Advisory status

| Advisory | Scope | Before | Resolution | Status |
|---|---|---|---|---|
| `python-jose` PYSEC-2026-4298 (no fixed release) | production | 3.5.0 | Replaced by `PyJWT==2.15.1` (uses the already-locked `cryptography`) | PASS (removed) |
| `ecdsa` PYSEC-2026-1325 (no fixed release) | production, transitive via python-jose | 0.19.2 | Gone with python-jose; `rsa` and `pyasn1` also left the lock | PASS (removed) |
| `pytest` PYSEC-2026-1845 | development | 8.3.4 | `pytest==9.2.0`; `pytest-asyncio` 0.25.0 → 1.5.0 and `pytest-cov` 6.0.0 → 7.1.0 (0.25 caps pytest < 9) | PASS |
| npm `next` GHSA-2464-fhr4-w9xw (critical) | production | 16.3.8 | `next` and `eslint-config-next` 16.4.6 | PASS |
| npm dev tooling, published since §16: `undici` (8 advisories, high, via jsdom), `zod` (high, via eslint-plugin-react-hooks), `@vitest/mocker`/`vitest`, `minimatch` + `typescript-eslint` chain (moderate) | development | — | In-range: vitest 4.1.12, jsdom 30.1.3 → undici 8.13.1, zod 4.6.7, typescript-eslint 8.74.0 → minimatch 11.0.9 | PASS |

Nothing was suppressed, ignored or downgraded. The npm lock was rewritten with
npm 11 (`npx npm@11`) because the distro npm 9.2.0 and npm 10 both crash in
arborist `loadPeerSet` (`Cannot read properties of null (reading 'edgesOut')`);
`npm ci` with npm 9 installs the result.

### 17.2 JWT replacement

Every former python-jose call site now uses PyJWT; there is no second JWT
implementation (`grep -rn "jose" app tests` finds only a comment in a test).

| Site | Change |
|---|---|
| `app/core/security.py` (access tokens, HS256/384/512) | Header `alg` must equal `JWT_ALGORITHM` before any key is tried; `sub`, `jti`, `exp`, `iat`, `iss` required; any `aud` claim rejected (cross-purpose tokens); a claim error after a verified signature no longer falls through to rotation keys; expiry still reported only after the signature verified. Claims and lifetime unchanged, so tokens issued before the swap stay valid until they expire (test `test_token_issued_by_previous_jwt_library_layout_still_verifies`). |
| `app/services/sso_service.py` (OIDC ID tokens, RS256) | JWK loaded with `jwt.PyJWK`; `iss`, `aud`, `sub`, `exp`, `iat` now required. Algorithm pin, kid/kty match and nonce check unchanged. |
| `app/services/native_push.py` (FCM RS256, APNs ES256) | Import swap only; same call signature. |
| Revocation, refresh rotation, replay detection | Untouched: they key on `jti`/`sid` and opaque refresh tokens, not the JWT library. |

Clients (web, SDKs, desktop, extension) treat access tokens as opaque. The
extension only redacts JWT-shaped strings. No client change was needed.

### 17.3 Results

| Gate | Command | Result |
|---|---|---|
| Auth unit + SSO + push tests | `.venv/bin/python -m pytest tests/unit/test_security.py tests/unit/test_native_push.py tests/api/test_org_enterprise_auth.py -q` (with `scripts/testenv.sh`) | PASS, 50 passed |
| New HTTP-level JWT tests | `pytest tests/security/test_jwt_api_rejection.py -q` | PASS, 2 passed (8 forgeries refused on `/auth/me`, `/conversations`, `/notifications/stream`; login → refresh → replay refused → logout revokes) |
| Full backend, Python 3.14 host venv | `. scripts/testenv.sh; .venv/bin/python -m pytest tests migration_tests -q` | PASS, 1733 passed, exit 0 (run before the 2 new HTTP tests were added) |
| CI `backend` job on Python 3.12 from the new locks | `scripts/ci_local_backend.sh` | PASS, all steps exit 0; 1700 passed, 35 skipped (the known Docker-image skips, §13.1) |
| CI `docker-tests` job | `scripts/ci_docker_tests.sh` (local mode, no pulls) | PASS, 61 passed, 0 skipped, including `test_ts_sdk_e2e` (TypeScript SDK auth) |
| Lock consistency | `scripts/lock_python_deps.sh` → `scripts/check_python_lock.py` | PASS, 80 prod / 92 dev pins, all hashed |
| Vulnerability scan on the locks | `python scripts/dependency_report.py --fail-on high` (pip-audit 2.10.1 + npm audit) | PASS, 0 findings, exit 0 |
| Frontend | `npx tsc --noEmit`; `npm run lint`; `npm test` | PASS: exit 0; exit 0; 166 tests passed |
| Frontend release build from `1868c2d` | `scripts/frontend_release_build.sh HEAD https://api.example.invalid <scratch>` | PASS: npm ci, lint, tests, build; origin inlined; `http://localhost:8001` absent from the client bundle; next 16.4.6 |
| Backend runtime image from `1868c2d` | `docker build --target runtime ...`; `pip freeze` → `check_python_lock.py --installed` | PASS: installed set equals the lock; no python-jose/ecdsa/rsa/pyasn1; PyJWT 2.15.1; labels carry version/revision; user `appuser`; `import app.main` on Python 3.12.15 |
| Linux desktop | `clients/desktop/package.json` | PASS (config): `linux.target` is `["deb"]` only; AppImage stays deferred. No package was rebuilt |

NOT TESTED in this campaign: Playwright E2E (`scripts/e2e_stack.sh`) and the
Chrome/Firefox extension verifiers. Hosted CI has not run (blocker 1).

Notes:
- The source still falls back to `http://localhost:8001` when
  `NEXT_PUBLIC_API_URL` is unset (`frontend/src/lib/api/client.ts:23`,
  `frontend/src/lib/sse/message-stream.ts:85`). That is the dev default. The
  release script refuses to build without the variable and fails if the
  fallback reaches the bundle; verified above.
- pytest-asyncio 1.x warns about sync tests that a module-level `pytestmark`
  marks as asyncio. These are warnings only; no test changed behaviour.
- PyJWT warns `InsecureKeyLengthWarning` only for the deliberately short wrong
  keys in negative tests. Production already refuses short `APP_SECRET_KEY`
  values (`ensure_safe_for_production`).
- Workflows (`ci.yml`, `security.yml`, `release.yml`) install only from the
  hashed locks, and run the lock checker, `dependency_report.py --fail-on high`,
  `npm audit --omit=dev` and Trivy. No missing or skipped security step was
  found; nothing changed there.

### 17.4 Status summary for §17

| Status | Items |
|---|---|
| PASS | all five advisory groups resolved; JWT replacement with negative tests; full suites on 3.14 and 3.12; docker-tests job; lock checker; scan 0 findings; frontend tsc/lint/tests/release build; runtime image matches lock; `.deb`-only config |
| FAIL | none |
| BLOCKED | hosted CI (no remote); production items 1–8 and 11 unchanged |
| NOT TESTED | Playwright E2E and extension verifiers this campaign |

## 18. Integration and client verification campaign (2026-11-24)

Scope: Playwright E2E, browser extensions, Linux desktop, SDK/CLI/MCP, CI.
All **local** results below are from the development host with disposable
databases (`aiagent_e2e`, `aiagent_test`), throwaway containers and disposable
browser profiles. No live DB access, migration, deployment, restart or push.
**Hosted CI: NOT RUN** (the repository still has no remote); §18.6 lists what it
would run and what is unverified.

### 18.1 Commits (all local, in order)

| Commit | Change |
|---|---|
| `34bb7e6` | Worker: webhook tasks use a loop-owned NullPool engine (defect, below) |
| `a382497` | E2E: loopback LLM stub; console/network diagnostics on more specs; auth lifecycle spec |
| `9784171` | Release scripts: relative out-dir resolved before entering the worktree (defect) |
| `de67040` | Desktop deb: always setuid `chrome-sandbox` (defect) |
| `d63f2da` | Desktop deb: install dir without spaces; adds `scripts/desktop_deb_verify.sh` (defect) |
| `f13f1e0` | Desktop harness: container caps; repack as root |
| `cd935ce` | SDK contract test (SDK calls vs OpenAPI) |
| `21be461` | CI: browser/extension/desktop/SDK jobs; fix unparseable `ci.yml` (defect) |

### 18.2 Defects found and fixed (each has a regression test)

1. **Webhook Celery tasks failed on every run after the first**
   (`attached to a different loop`). `deliver_due` / `purge_old_deliveries` used the
   process-wide pooled engine inside per-task `asyncio.run()` loops. Seen in the
   isolated E2E worker (20 errors per suite run). Fix: `worker_session_factory()`
   (NullPool, owned by the task loop). Test: `tests/integration/test_webhook_worker_loop.py`
   (real PostgreSQL; fails without the fix, 2 failed, passes with it). The live
   worker log showed no such errors in 24 h because it only consumes the `chat`
   queue; the deployed images also predate the fix.
2. **The isolated E2E stack sent prompts and the real OpenRouter key to the
   external provider.** It inherited `.env`. Now a deterministic loopback stub
   (`scripts/e2e_llm_stub.py`) and a placeholder key; `E2E_REAL_LLM=1` opts back in.
   Final run: 0 requests to `openrouter.ai` in the API and worker logs.
3. **Release scripts silently produced nothing with a relative out-dir**
   (artifacts written inside the temporary worktree and deleted; exit 0).
   Test: `tests/unit/test_release_script_paths.py`.
4. **Desktop `.deb`: `chrome-sandbox` left 0755 on hosts that restrict
   unprivileged user namespaces.** The stock electron-builder postinst chmods 4755
   only when `unshare --user true` fails; on Ubuntu 24.04+
   (`kernel.apparmor_restrict_unprivileged_userns=1`, this host) it succeeds, so the
   app aborts at start (reproduced on the extracted package:
   `SUID sandbox helper binary was found, but is not configured correctly`). A custom
   `afterInstall` always sets 4755 (Chromium still prefers userns). Test:
   `clients/desktop/test/release-config.test.js`. Not run on the host itself (would
   need an install; not permitted), so the Ubuntu 24.04 desktop outcome is inferred
   from the reproduction, not observed after install.
5. **Desktop `.deb`: install path `/opt/AI Agent Platform/` contains spaces.**
   Chromium runs the setuid helper through a whitespace-splitting wrapper, so wherever
   the setuid sandbox is in use every launch died with
   `LaunchProcess: failed to execvp: /opt/AI`. `productName` is now `AI-Agent-Platform`
   (install dir `/opt/AI-Agent-Platform`); the desktop entry keeps
   `Name=AI Agent Platform`. User data stays under `~/.config/ai-agent-platform-desktop`
   (name comes from `package.json`; the harness hashes confirm it is preserved).
   **This contradicts §14.2's "packaged sign-in PASS" for the earlier package**; I could
   not reconcile that result (the container flags of that run were not recorded), so
   treat §14.2's packaged-launch evidence as superseded by §18.4. `productName` is
   shared with the unbuilt Windows/macOS targets, whose artifact names will change.
6. **`ci.yml` was not valid YAML** (`--only-binary=:all: -r` in a plain scalar). Hosted
   CI would have rejected the workflow. Test: `tests/unit/test_ci_workflows_parse.py`.

### 18.3 Browser E2E and extensions (isolated stack, API `127.0.0.1:8110`)

| Check | Command | Result |
|---|---|---|
| Playwright, production build, 14 specs | `cd frontend && E2E_API_URL=http://127.0.0.1:8110 PLAYWRIGHT_PROD=1 npx playwright test` | **PASS 14/14** (1.2 min), exit 0 |
| Diagnostics | `watchPage().assertClean()` now on 7 of 9 specs (was 3): console errors, failed requests, 5xx, any `/api/` call to another origin all fail the test | no findings |
| Auth lifecycle (new) | `register-test.spec.ts`: register, catalog, authenticated reload, sign out, protected-route redirect, sign in | PASS |
| Extension unit tests | `cd extension && npm test` | **PASS 21/21** |
| Chrome (Chromium 156, disposable profile) | `node extension/scripts/verify_chrome.mjs http://127.0.0.1:8110` | **PASS 28/28** |
| Firefox 159 (disposable profile, BiDi) | `.venv/bin/python extension/scripts/verify_firefox.py http://127.0.0.1:8110` | **PASS 25/25** |

The Firefox port-less host permission and the "no extension origin in backend CORS"
decisions (`0240ac0`) are unchanged and still pinned by tests. No permission was
broadened. Execution-progress spec: the stub delays the post-tool answer 15 s
(`E2E_LLM_STUB_TOOL_DELAY`) so the dropped-connection step still happens mid-run.
Limits unchanged from §13.2: native permission bubble, context-menu click and the real
side-panel container are not automatable; Chrome runs a copy that pre-grants the one
loopback origin. `specs` without `watchPage`: `browser-verification`, `hydration-check`
(they collect console errors themselves for hydration only).

### 18.4 Linux desktop `.deb` (disposable `ubuntu:22.04` container)

Build: `scripts/desktop_release_build.sh HEAD https://app.test:8443 .release/desk-final`
(exit 0; sha256 `6f44fefcd8861dade873bbc86b1f0068ee9e4a7024d89b0a7b61b807c9825a58`,
built from `21be461`). Harness: `scripts/desktop_deb_verify.sh <deb> <frontend-release>`
(new, committed). It creates a per-run CA, runs its own API (`127.0.0.1:8111`, CORS for
`https://app.test:8443`) and `next start`, terminates TLS with socat, and drives the
renderer over CDP. The container gets `CAP_SYS_ADMIN` and unconfined seccomp (Docker
otherwise forbids the namespaces the sandbox creates); the app is not given `--no-sandbox`.

| Item | Result |
|---|---|
| Clean install via apt on bare 22.04 | PASS; 0 unresolved libraries; `.desktop` file present |
| `chrome-sandbox` | 4755 root (also after upgrade) |
| Launch + HTTPS sign-in over CDP | PASS, stable on `/chat` |
| `--no-sandbox` in any process command line / source | 0 (release script also greps the shipped files) |
| Renderer sandbox flags in `main.js` | `sandbox: true, contextIsolation: true, nodeIntegration: false` (pinned by test) |
| Clean shutdown (SIGTERM) | no leftover processes |
| Upgrade 0.1.0 -> 0.1.1 | PASS; 7/7 data hashes identical; sign-in again PASS |
| Uninstall (`apt purge`) | `/opt/AI-Agent-Platform`, `/usr/bin` link and `.desktop` removed; user data kept (expected) |

Caveats: the "0.1.1" is the same payload repacked with a bumped control version
(`dpkg-deb --root-owner-group`), so it tests package mechanics, not a new build.
`kernel.apparmor_restrict_unprivileged_userns=1` itself is not exercised inside the
container. Not tested: keyring-backed session restore, a real desktop session, Wayland.
The host's own app and user data were never touched.

### 18.5 Developer ecosystem

| Check | Result |
|---|---|
| TypeScript SDK `cd sdks/typescript && npm test` (build + 11 tests) | **PASS 11/11** |
| Python SDK + CLI + MCP + SDK e2e + TS SDK e2e: `PYTHONPATH=sdks/python .venv/bin/python -m pytest sdks/python/tests tests/integration/test_sdk_e2e.py tests/integration/test_ts_sdk_e2e.py -q` | **PASS 39, 0 skipped** (the TS e2e needs the built dist) |
| `.venv/bin/python scripts/sdk_reconnect_check.py http://127.0.0.1:8110` | PASS (typed `ConnectionFailed` during an outage, same client works after restart) |
| SDK vs OpenAPI (new `tests/unit/test_sdk_openapi_contract.py`, 9 tests) | PASS: 31 operations per API-key client (Python sync/async, TypeScript) all exist in the public OpenAPI; streaming path exists; 17 management calls exist in the full spec; TypeScript covers every Python operation |

Streaming/resume, retries, idempotency keys and error mapping are covered by the
existing SDK/e2e suites above (they all passed). Limits: the SDK models are handwritten,
so the contract test checks operations (method+path+scope), **not** response field-level
schemas. There is no generated API documentation to diff beyond the served public
OpenAPI document, which the contract test builds with `build_public_openapi`.

### 18.6 CI (hosted: NOT RUN)

Existing workflows: `ci.yml`, `security.yml`, `release.yml`. Changes in `21be461`:
`browser-e2e` matrix (`playwright`, `extension-chrome`, `extension-firefox`,
`desktop-deb`), `client-unit-tests` (extension, desktop, mobile), backend job builds the
TypeScript SDK and runs the Python SDK suite. They reuse the existing scripts; the E2E
scripts gained `E2E_EXTERNAL_SERVICES=1` and `PYTHON` so they run on service containers.
Validated locally: all workflows parse; external-services mode brought up the API,
worker, beat and stub, seeded, and served a registration against throwaway
Postgres/Redis from a source copy with **no `.env`**. **Unverified on a hosted runner:**
the Playwright browser download, preinstalled-Firefox compatibility with
`verify_firefox.py` (written against snap Firefox), the electron-builder download, and
Docker capabilities for the desktop job.
**Cannot run on hosted Linux:** Windows (nsis) and macOS (dmg) installers, code signing,
Android/iOS builds, keyring-backed desktop session restore, Chrome's native permission
prompt, branded Google Chrome.

### 18.7 Final suites (after all fixes, code HEAD `21be461` (this report is the next commit))

| Suite | Command | Result |
|---|---|---|
| Backend + migrations + Python SDK, Python 3.14 host | `. scripts/testenv.sh; PYTHONPATH=sdks/python .venv/bin/python -m pytest tests migration_tests sdks/python/tests -q` | **1793 passed**, exit 0 (7 m 11 s) |
| ci.yml backend job on Python 3.12 | `scripts/ci_local_backend.sh` | **1721 passed, 35 skipped**, all steps exit 0. Skips: Docker/AppArmor/systemd-analyze items as before, plus the TS e2e (no node in that image; hosted CI now builds the SDK) |
| Frontend | `npx tsc --noEmit`; `npm run lint`; `npm test` | tsc 0; lint 0 errors (14 pre-existing warnings); vitest **166/166** (26 files) |
| Client unit | `npm test` in `extension`, `clients/desktop`, `clients/mobile` | 21/21, 8/8, 3/3 |

### 18.8 Status summary for §18

| Status | Items |
|---|---|
| PASS | Playwright 14/14; Chromium extension 28/28; Firefox 25/25; `.deb` install, sandboxed launch, HTTPS sign-in, upgrade with data kept, purge; TS SDK 11/11; Python SDK/CLI/MCP and both e2e 39; SDK-vs-OpenAPI; all backend/frontend/client suites |
| FAIL | none open |
| BLOCKED | hosted CI (no remote); Windows/macOS installers (toolchains, signing identities); Android/iOS; production blockers 2-8 and 11 unchanged |
| NOT TESTED | any hosted-runner execution; Ubuntu 24.04 desktop install on a real host; keyring session restore; field-level SDK schema parity |

Blocker 9 (Firefox CORS) stays resolved by the `0240ac0` decision; blocker 10 is
reduced (hosted CI now builds the TS SDK; Docker-image tests still skip there).
Process note: `scripts/e2e_stack.sh` (and `sdk_reconnect_check.py`, which restarts it)
bind 8110; the stack is stopped. The one stray `ci_probe` user created while validating
CI mode was in the disposable `aiagent_e2e` DB.

## 19. Performance campaign (2026-11-28)

Scope: latency of the chat and job paths. Nothing was deployed, pushed or
restarted; no live database was touched. Every measurement below comes from
the isolated E2E stack (`scripts/e2e_stack.sh`, API `127.0.0.1:8110`, DB
`aiagent_e2e`, Redis 12/13) with the **deterministic LLM stub**
(`scripts/e2e_llm_stub.py`), not a real provider. No real-provider
measurement was made (none is authorised in the test configuration).
Unless noted: n=20, TZ=UTC. The figures are relative comparisons on one host
and are not production latencies.

### 19.1 Commits (all local, in order)

| Commit | Change |
|---|---|
| `ee58115` | Chat: post-commit outbox dispatch hint (accepted earlier: complete p50 ~2.0 s -> ~0.17 s) |
| `540286f` | Real LLM token streaming, persisted as durable `reply_delta` events; migration `f1a3c5e7b9d2` |
| `da66091` | SSE: Redis Pub/Sub wake-ups, with PostgreSQL polling kept as the durable fallback |
| `3d1c258` | Post-commit dispatch hint for every non-chat outbox producer |
| `8ff6532` | Fixes: host-timezone timestamp skew (confirmed defect); org-scope cartesian-product warning |

### 19.2 Measurements (before -> after, p50 unless stated)

| What | Bench | Before | After |
|---|---|---|---|
| Time to first reply text (events API, 20 ms polling), stub 0.02 s/word, 40 words | `bench_chat_latency.py`, streaming off vs on, 2 runs each | 2058 / 2053 ms | 459 / 466 ms |
| Reply complete (same) | same | 2062 / 2056 ms | 2107 / 2105 ms (about +50 ms of delta writes) |
| `reply_delta` commit -> SSE delivery | `bench_sse_latency.py`, before = `540286f`, 3 runs each | 276-277 ms (p95 446-452) | 10.5-11 ms (p95 78) |
| `execution_started` commit -> SSE delivery | same | 155 ms | 13 ms |
| POST -> completed reply over a real SSE connection | same | 2518-2519 ms | 2092-2108 ms |
| Background job created -> worker started | `bench_job_dispatch.py` (`POST /api/v1/memories/consolidate`), 2 runs each | 1279 / 502 ms (p95 1951 / 1957, mean 1140 / 975) | 53 / 53 ms (p95 62 / 69) |

Notes. The stub is given the same total generation time whether it streams
or not. In the SSE bench, `execution_queued` and `agent_selected` still
show about 300 ms: `created_at` is PostgreSQL `now()`, the start of the
~300 ms POST transaction, so this is not delivery delay. Sandbox, code,
browser and marketplace rows use the same dispatch hook, but they were not
benchmarked: the E2E stack runs no sandbox worker.

### 19.3 Design and invariants

- **Streaming** (`OpenRouterClient._stream`): `stream: true` with
  `include_usage`. It has the same total deadline, per-read timeout, circuit
  breaker and error mapping as the non-streaming path. Errors that arrive
  mid-stream as chunks are mapped too. A stream that ends without a finish
  marker is a `ProviderError`.
- **Fallback:** a client without `supports_streaming` gets one non-streaming
  request (`LLM_STREAMING_ENABLED=false` forces this everywhere).
- **Segments:** every LLM round, fallback model, retry and recovered attempt
  starts a new segment. The final `message_update` stays authoritative.
- **Secrets:** configured secrets are removed from the cumulative text, and a
  tail that could still turn into one is held back. A secret split across
  provider chunks is never written.
- **Cancellation:** each delta write checks, under the execution row lock,
  that the attempt still owns a running execution. A cancel therefore stops
  streaming at the next flush, not at the next heartbeat.
- **Not token-streamed:** orchestrated (multi-agent) executions. They still
  report through contributions plus the final message.
- **SSE:** a notification is an empty `PUBLISH` sent after commit (never on
  rollback) per conversation. Each API process holds one pattern
  subscription. Order, de-duplication and ownership still come from the
  PostgreSQL cursor read. A lost notification costs at most
  `SSE_FALLBACK_POLL_SECONDS` (2.0 s; 0.5 s while Redis is down). Channels
  include the Redis database index.
- **Dispatch hint:** fire-and-forget after commit. It is capped at 0.5 s,
  never raises and never retries. Beat polling, row-locked outbox claims and
  atomic job/sandbox claims are unchanged, so correctness never depends on
  the hint.
- **Migration `f1a3c5e7b9d2`:** widens the event-type CHECK (NOT VALID, then
  VALIDATE). VALIDATE scans `execution_events` under the ACCESS EXCLUSIVE
  lock taken by DROP CONSTRAINT, so run it in a quiet window on a large
  table. Downgrade deletes `reply_delta` rows. Tested upgrade -> downgrade
  -> upgrade on `aiagent_test`, plus the CI migration gate.
- **New load:** a streamed reply writes about one event per 100 ms
  (`LLM_STREAM_FLUSH_INTERVAL_MS`). A 40-word reply produced about 7 rows.
  Long replies add rows to `execution_events` and need retention.

### 19.4 Defects found and fixed (each has a regression test)

| Defect | Evidence | Fix |
|---|---|---|
| Naive `datetime.utcnow()` written to `timestamptz` is stored as local time: 5 h early in a UTC+05 process (15 sites: worker claim/completion, sandbox/browser termination, outbox `delivered_at`). Masked in containers (UTC). | Reproducer: naive skew -5:00:00, aware 0. Test fails with 18000 s skew before the fix | Aware UTC datetimes; `tests/integration/test_timestamps_host_timezone.py` |
| `org_visible` EXISTS joined members and organizations only through the outer column: SQLAlchemy cartesian-product warning on every tenant-scoped query (results were correct) | Warning traced to `conversation_repository.get_owned` | Explicit join; tests pass with `SAWarning` as an error |

### 19.5 Final gates (code `8ff6532`)

| Gate | Command | Result |
|---|---|---|
| Python 3.14, full suite | `. scripts/testenv.sh; .venv/bin/python -m pytest tests migration_tests -q` | 1850 passed, exit 0 (warnings 112 -> 39) |
| Python 3.12 CI backend job | `scripts/ci_local_backend.sh ee58115` | all steps exit 0; 1810 passed, 40 skipped (node, docker, systemd absent in the container); SDK/CLI/MCP 37 passed |
| Frontend unit | `cd frontend && npx vitest run` | 186 passed (28 files) |
| Frontend types / lint | `npx tsc --noEmit`; `npx eslint` (changed files) | clean; 0 errors (10 warnings, pre-existing) |
| Browser E2E (streaming on, stub streams) | `E2E_API_URL=http://127.0.0.1:8110 npx playwright test` | 14/14 passed |

### 19.6 Status summary for §19

| Status | Items |
|---|---|
| PASS | token streaming; Pub/Sub SSE delivery with fallback; job dispatch hint; timezone and cartesian fixes; all gates above |
| FAIL | none open |
| NOT TESTED | real-provider TTFT; streaming through a TLS proxy or load balancer; sandbox/browser dispatch latency; multiple API processes against one Redis (each process subscribes on its own; covered by design, not exercised) |
| Deployment | not done: the deployed images predate all of §19, and migration `f1a3c5e7b9d2` is pending on live |

## 20. Agent execution campaign (2026-11-28)

### 20.1 Multi-agent orchestration lifecycle

Inspected `app/agents/multi_agent_orchestrator.py` and its worker path
(`app/workers/tasks.py`). Gaps found and fixed:

| Gap (verified in code) | Fix |
|---|---|
| No event when a specialist *starts*; the UI could only show finished contributions | New durable `agent_started` event (agent, position, total); migration `a7c3e9d1f5b2` widens the event-type CHECK (superset, NOT VALID + VALIDATE; downgrade deletes the rows) |
| A retried/recovered attempt re-ran every specialist, repeating their tool side effects | Worker passes contributions already persisted as `execution_contribution` events (`_persisted_contributions`); those agents are skipped. Failed ones are re-run |
| A failed synthesis returned the raw contributions as a normal-looking success | `execution_completed` now carries `partial: true, degraded: ["synthesis_failed"]`; the reviewer is not run on the raw text |
| Cancel took effect only at the next heartbeat, so the next specialist (and its tools) could still start | `ExecutionProgress.assert_owned` (row lock FOR KEY SHARE, shared with the reply stream) runs before every specialist |
| Timeline did not show failed contributions or partial results | `execution-timeline.tsx` renders agent-working rows, per-agent errors and a partial-result notice |

Specialists stay sequential by design (shared context; one DB session).
Parallel independent branches remain the goal-run path.

Tests: `tests/integration/test_orchestration_lifecycle.py` (partial failure,
failed synthesis, all agents failing, recovered attempt reuses persisted
contributions, cancel between agents) on real PostgreSQL with a scripted
provider; `frontend/tests/execution_timeline_platform.test.tsx`.

Gates (this checkpoint):
- `. scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q` (3.14): 1855 passed, exit 0
- `scripts/ci_local_backend.sh` (3.12): 1815 passed, 40 skipped (Docker-CLI tests), exit 0
- `cd frontend && npx vitest run`: 187 passed; `npx tsc --noEmit`: exit 0

## 21. Execution-event retention and archive (2026-11-28)

Scope: bound `execution_events` without weakening live progress, stream
resume, history or orchestration resume. Code:
`app/services/execution_event_retention.py`, union reads in
`app/repositories/execution_event_repository.py`, Celery task
`retain_execution_events` (Beat `retain-execution-events`), migration
`b3d5f7a9c1e4`. Operator docs: DEPLOYMENT.md, "Execution-event retention
and archive".

Measurement (before deciding policy):
- `aiagent_e2e` (stub LLM, 374 completed executions, read-only queries):
  3,785 events; `reply_delta` 1,127 (30%), each lifecycle type 374, tool
  events 10. Avg 8.1 events/execution, max 13. The live DB was not queried.
- With real replies the share is far higher: one `reply_delta` per
  100 ms flush (`LLM_STREAM_FLUSH_INTERVAL_MS`), i.e. ~10 rows/s while a
  reply streams, against ~6 lifecycle rows per execution. This is an
  estimate from the code path, not a production measurement.
- Terminal `reply_delta` rows are redundant: the reply is on the message
  row and in `message_update`, which the frontend uses in place of streamed
  text (`frontend/src/lib/sse/reply-stream.ts`).

Policy: (1) after 24 h, delete `reply_delta` rows of terminal executions;
(2) after 30 days, move every remaining event of terminal executions into
`execution_events_archive`, keeping event_id, sequence and created_at. Only
`completed/failed/cancelled` executions qualify. No code path reopens one,
and recovery acts only on open executions. Pending/running executions are
never touched at any age. Archived rows are kept until conversation/user
deletion (FK cascade).

Guarantees and how they are kept:
- Readers (history API, SSE poll/replay, `get_max_sequence`,
  orchestration `_persisted_contributions`) read `execution_events UNION
  ALL execution_events_archive`. An execution moves atomically, so the two
  halves never overlap.
- Each batch is one transaction. Rows are locked `FOR UPDATE SKIP LOCKED`
  with eligibility re-checked under the lock. Events are moved with
  `DELETE ... RETURNING` feeding `INSERT` in a single statement, then the
  marker is set. This lock conflicts with the append lock and with the FK
  check of event inserts, so a writer is never lost. A busy execution
  waits for the next pass, and concurrent passes take disjoint batches.
- `append()` on an archived execution continues after the archived max
  sequence, so there are no duplicate sequences.
- Interruption rolls back the whole batch. Markers make every pass
  idempotent and resumable.

Migration `b3d5f7a9c1e4` (revises `a7c3e9d1f5b2`): new table (PK event_id,
UNIQUE (execution_id, sequence), FK to executions ON DELETE CASCADE),
two nullable columns on executions (metadata-only), and two partial indexes
on `executions.completed_at` built CONCURRENTLY. No data is moved by the
migration. Downgrade first moves archived rows back into `execution_events`,
then drops the new objects. Compacted deltas are not restored, by policy.
`scripts/migration_gate.py`: ok. Compatibility: until something is archived,
old and new versions see identical logs. After that, roll back with
`alembic downgrade`, not by running the old image against the upgraded
schema. The migration was applied only to `aiagent_test` and to throwaway
databases, never to the live database.

Bench (`scripts/bench_event_retention.py`, throwaway DB, 5,000 finished
executions over 90 days × 56 events + 200 running; 291,200 rows):
- one pass: 247,200 deltas compacted, 19,998 rows archived (3,333
  executions), 26 batches, 0.49 s (~550k rows/s, ~19 ms per 200-execution
  batch); second pass: 0 batches.
- hot table 291,200 → 24,002 rows (file size unchanged until autovacuum
  reuse / `VACUUM FULL`); archive 4.9 MB.
- SSE poll (10 open executions), raw SQL p50/p95: live-only 0.20/0.52 ms,
  union 0.21/0.49 ms; the plan adds one empty index probe on the archive.
  History page of an archived execution after archiving: p50 0.96 ms
  (repository call).

Tests: `tests/integration/test_execution_event_retention.py` (15, real
PostgreSQL): open/recent untouched, compaction + idempotence, verbatim
archive + every repository read, history API + IDOR 404, SSE reconnect
replay of archived executions, orchestration resume from archived
contributions, late append sequence, cascade, batch limits/resume, 4
concurrent passes, mid-batch crash rollback, concurrent uncommitted writer
(skipped, not blocked, event survives), disabled no-op, Celery task, config
validation. Mutation check: with the archive half of the union disabled,
8 of them fail. `migration_tests/test_execution_event_archive_migration.py`:
real upgrade/downgrade/upgrade on a throwaway DB, checking columns, index
validity/predicates, constraints, untouched existing rows and verbatim
restore on downgrade.

Gates:
- `. scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q -p no:cacheprovider` (3.14): 1872 passed, exit 0
- `scripts/ci_local_backend.sh` (3.12): 1832 passed, 40 skipped (Docker-CLI tests), lint + migration gate ok, exit 0
- `cd frontend && npx vitest run`: 187 passed, exit 0; `npx tsc --noEmit`: exit 0
- Playwright not run: no frontend change, and the API responses are
  unchanged (only `reply_delta` rows, which the timeline never shows,
  disappear from executions finished more than 24 h ago).

Limitations:
- No archive purge: archived events grow until the conversation/user is
  deleted. A time-based archive expiry needs an audit/legal decision.
- Disk is not returned to the OS without `VACUUM FULL`/`pg_repack`
  (operator decision, takes locks).
- Volume share in production is estimated from the code path, not measured
  on live data.
- Not deployed. The first run after deploy works through existing history
  at most 4,000 executions per 5-minute tick (defaults).
- An OLD image running against an upgraded DB will not see archived
  events.

## Planning and goal execution reliability (2026-11-29)

Commit: `387d302`. Scope: the existing goal-run / workflow-run executor
(`app/workers/job_handlers/workflow_run.py`); no new orchestration system, no
migration (state in existing `workflow_runs` JSONB columns and `tool_approvals`).

Defect fixed: `app/workers/jobs.py` -- when the stale-job reaper re-queued a
slow-but-alive attempt and a new worker claimed it, the old worker's failed
heartbeat raised `JobCancelled` and ran `on_failure` with the job's *current*
payload, cancelling the run under the new worker. A lost lease now stops the old
attempt without `on_failure`.

Implemented:
- Recovery takeover: a job that finds its run `running` bumps `attempt` in a
  guarded update and moves the job payload to it (`WorkflowRepository.take_over`),
  fencing the previous holder out of all writes.
- Interrupted steps re-run with `recoveries`; beyond `WORKFLOW_STEP_MAX_RECOVERIES`
  (default 2) they fail with the reason. Completed steps never re-run.
- Definition re-checked for unknown deps/cycles before execution
  (`dependency_graph_error`, shared with request validation).
- Per-step human approval (`requires_approval`): run parks `paused`, approval row
  `tool_id='workflow.step'`; owner-only, single-use decision via the approvals API
  re-queues from the checkpoint; resume refused while pending; reject fails the
  step and a retry asks again; expired approval is re-asked on resume.
- Partial completion: `partial` on run responses, `partial_completion` decision,
  failed branches excluded from merge, all-final-branches-failed => failed.
  `skip_reason` on skipped steps.
- History: `decisions` kept for all runs; new kinds recovered, checkpoint,
  step_retry, cancelled, job_ended, plan_invalid, step_* approval kinds. Cancel and
  job failure close `running` steps (`cancelled` / `interrupted`). Frontend
  goal-run view renders all of it; SDK types gain `partial`.

Tests: `tests/integration/test_goal_execution_reliability.py` (17, real
PostgreSQL): crash recovery under new token, poison-step limit, slow worker
overtaken (no writes, no cancel), lease-lost runner, duplicate dispatch + fresh
API process, diamond DAG order + concurrency + checkpoints, cyclic stored plan,
failed-branch retry without re-running the good branch, retry decisions, partial
failure, all-branches-failed, deterministic merge order, cancel + ownership,
step approval approve/reject/expire/IDOR/double-decide, retention pass leaves run
history intact. Mutation check: with the app changes stashed, 15 of 17 fail (the
duplicate-dispatch and merge-order tests guard behaviour that was already correct).
Frontend: 1 new GoalRunView test; Playwright `tests/goals-page.spec.ts` (new).

Gates:
- `. scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q -p no:cacheprovider` (3.14): 1889 passed, exit 0
- `scripts/ci_local_backend.sh` (3.12): 1849 passed, 40 skipped (Docker-CLI tests), lint + migration gate ok, exit 0
- `cd frontend && npx vitest run`: 188 passed; `npx tsc --noEmit`: exit 0; `npm run lint`: 0 errors (14 pre-existing warnings)
- Playwright on the isolated stack (`scripts/e2e_stack.sh`, :8110):
  goals-page, platform-pages, hydration-check, responsive: 5 passed

Limitations:
- A step interrupted mid-execution is still at-least-once: tool side effects it
  committed before the crash can repeat when it re-runs (now bounded and recorded).
  Addressed for side-effecting tools by "Durable tool-level idempotency" below.
- Goal-run history is the run row's `decisions` log, not chat `execution_events`
  (those are keyed to chat messages); goal runs have no SSE stream -- the UI polls.
- The in-step tool approval gate (`WorkflowApprovalGate`) still waits inside the
  worker up to `APPROVAL_TIMEOUT_SECONDS`; only step-level checkpoints park.
- Not deployed.

## Durable tool-level idempotency (2026-11-29)

Commit: `e9cca13`.
Scope: the existing `ToolExecutor` path used by goal/workflow steps and chat
executions; no second execution system. Migration `d4e6f8a0b2c3` (new table
`tool_operations`; additive, no existing data touched).

Implemented:
- Ledger `app/tools/idempotency.py`: stable operation key
  `sha256(v1|user|run-or-execution|step|tool|args digest|ordinal)`, fencing
  attempt stored per row; states pending -> executing -> completed / failed /
  uncertain, each a compare-and-set (`app/repositories/tool_operation_repository.py`).
- Tool contract: `side_effect_for()` (none / repeatable / external),
  `provider_idempotency()`, `reconcile()`, `ToolOutcomeUncertain`,
  `record_operation_reference()`. Classified: memory_save, code_write_file,
  code_run, non-sensitive browser (repeatable); code_edit_file,
  integration_run_tool, integration writes, approval-needing browser batches
  (external). Read-only tools are never recorded.
- Recovery: completed -> stored (sealed) result replayed, no approval asked;
  in-flight -> waited for; interrupted repeatable -> re-run; provider key ->
  re-sent with the same key; else reconcile from reference/target state, else
  `uncertain` (never repeated automatically).
- Integrations: optional manifest `idempotency_header`; writes carry the key;
  `safe_http` distinguishes not-sent from sent-without-answer.
- Owner reconciliation API: `GET /api/v1/tool-operations`,
  `POST /api/v1/tool-operations/{id}/resolve` (owner only, audited, interactive
  login only). Run decisions `operations_replayed` / `operation_uncertain`,
  rendered in the goal-run view. Sealed results added to `rotate_secrets`.

Tests: `tests/integration/test_tool_idempotency.py` (31, real PostgreSQL):
recovery replay, crash at 6 persistence boundaries, slow predecessor,
4-way concurrent dispatch, lost result write (+ reconciliation), provider key,
failed retry, uncertain from tool/timeout/cancel, approval (no re-approval on
replay, denial records nothing), API resolve + IDOR, cross-user/run key scope,
scope-mismatch fail-closed, read-only unaffected, key rotation, and 3 goal-run
end-to-end tests through the real job/recovery path. Plus 4 integration-tool
tests, 5 connector unit tests, migration round trip + gate. Mutation check: with
the ledger disabled in the executor, 24 of 27 ledger tests fail.

Gates:
- 3.14 `. scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q -p no:cacheprovider`: 1931 passed, exit 0
- 3.12 `scripts/ci_local_backend.sh`: 1891 passed, 40 skipped (Docker-CLI), exit 0
- `cd frontend && npx vitest run`: 189 passed; `npx tsc --noEmit` exit 0; `npm run lint` 0 errors (14 pre-existing warnings)
- Playwright, isolated stack :8110: goals-page, platform-pages, hydration-check: 4 passed

Limitations (honest scope):
- NOT exactly-once for arbitrary external systems. Without provider
  idempotency or a reconciliation path an interrupted external call is
  at-most-once: held `uncertain` until the owner resolves it.
- `idempotency_header` is trusted as declared; the platform cannot verify the
  service really deduplicates.
- A re-run whose model picks different arguments is a different operation.
- `repeatable` tools may run twice after an interruption (harmless by design).
- No UI for resolving uncertain operations yet (API only); not in SDKs.
  (Closed by "Uncertain-operation reconciliation and owner resolution" below.)
- Not deployed; no live provider used.

## Uncertain-operation reconciliation and owner resolution (2026-11-29)

Commit: `03c2994`. Builds on
e9cca13 / dfceb6d; the idempotency ledger is extended, not rewritten.
Migration `e5f7a9b1c3d4` (new table `tool_operation_decisions`; three NULLable
columns on `tool_operations`; catalog-only, no index on an existing table).

Implemented:
- Owner API: `GET /api/v1/tool-operations/{id}` (detail, reference, history),
  `POST .../resolve` (`confirmed_applied` | `confirmed_not_applied` |
  `unresolved`, legacy aliases kept), `POST .../reconcile` (verification via the
  tool's `reconcile()`, never re-executes, bounded timeout). Owner-only (404),
  interactive login only, rate limited, `Idempotency-Key` stored durably with the
  decision. Compare-and-set on (uncertain, tries) + partial unique index: one
  final decision per uncertainty episode. Audit row per new decision, same
  transaction. Final decisions irreversible (no correction workflow).
- Verified vs asserted: `resolution_kind` `verified` / `owner_confirmed`;
  decision `actor` + `verified` (DB check: an owner decision is never verified).
  Automatic ledger reconciliation also records a verified decision.
- Original arguments + call context sealed (`tool-operation-arguments`, added to
  `rotate_secrets`); timestamps and run/execution references preserved.
- Integrations: optional manifest `request_id_header`, `operation_lookup_path`
  (provider-native lookup: 2xx applied, 404 not applied, else unknown).
- Notifications: `tool_operation.uncertain`, once per episode (CAS on
  `notified_tries`), through `SmartNotifier` preferences; also a webhook event.
- UI `/operations` (nav "Uncertain actions"), links from notifications and the
  goal-run view. SDKs: Python and TypeScript `ManagementClient` methods.

Tests:
- `tests/integration/test_uncertain_operation_resolution.py` (14): cross-user
  404s, unresolved -> confirmed with history and audit, irreversibility, new
  episode after "not applied", duplicate key replay + reused-key 409, 5
  concurrent identical requests -> 1 decision, 6 concurrent conflicting -> 1
  winner, service-level race on separate connections, DB guard, owner-triggered
  verified applied/not applied, unknown/no-path/timeout stay uncertain,
  automatic verified decision, sealed arguments, notify-once incl. 6 concurrent
  announcements, mute and quiet-hours preferences.
- `tests/api/test_uncertain_reconciliation_services.py` (8): stateful fake
  provider at the `safe_http.request` seam (applied-but-lost, never-arrived,
  lookup 503, automatic lookup, manifest validation); browser reconciliation
  from real `browser_actions` rows (completed, still running, another user's
  action -> not readable).
- Migration round trip `migration_tests/test_tool_operation_decisions_migration.py`, chain, gate.
- SDKs: Python 1 new test, TypeScript 1 new test. Frontend: 5 component tests;
  Playwright `tests/uncertain-operations.spec.ts`.

Gates (all executed):
- 3.14 `. scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q -p no:cacheprovider`: 1955 passed, exit 0
- 3.12 `scripts/ci_local_backend.sh`: 1915 passed, 40 skipped (Docker-CLI), SDK 38 passed, exit 0
- `ruff check --isolated --select E9,F63,F7 app tests scripts`: pass; `scripts/check_class_shadowing.py`: pass; migration gate: ok
- `cd sdks/typescript && npm test`: 12 passed
- `cd frontend && npx vitest run`: 194 passed; `npx tsc --noEmit` exit 0; `npx eslint .` 0 errors (14 pre-existing warnings)
- Playwright, isolated stack :8110: full suite 16 passed (incl. the new spec)

Limitations:
- Not exactly-once for arbitrary external systems; a verified result is only as
  good as the external system's answer (lookup 404 trusted as declared).
- "Isolated test services" are in-process fakes / test-DB rows; no real
  provider or real browser worker was used for reconciliation.
- The Playwright spec covers the empty state and a refused deep link; an
  end-to-end browser flow with a real uncertain operation was not run (no seeding
  path into `aiagent_e2e`); resolution UI is covered by component tests.
- Operations created before `e5f7a9b1c3d4` have no sealed arguments: owner-only.
- Not deployed; live DB not migrated.

## End-to-end uncertain-operation resolution verification (2026-11-29)

Scope: the owner's resolution journey for an uncertain operation, driven in a
real browser against freshly built application images in a disposable stack.
Builds on `03c2994`; no backend application code changed.

### What was added

- **Fixture** `scripts/e2e_seed_uncertain_op.py` (+ wrapper `.sh`): a CLI, not an
  endpoint (no seeding route exists in any build). Refuses unless `DATABASE_URL`
  names `aiagent_e2e` and the owner is an existing `pw_*` account the suite
  registered. Seeds a marker conversation, failed execution and one `uncertain`
  row for the synthetic, unregistered tool `e2e_synthetic_send`; arguments
  (including a synthetic secret) are stored only via the real `seal_arguments`
  plus the real redacted summary; the owner is notified through the real
  `announce_uncertain`. `cleanup` deletes only that owner's marker
  conversations (cascade) and their notifications; `audit` is read-only.
  In the image stack it runs inside the API container (stdin), so the stack's
  own key seals the arguments.
- **Disposable image stack** `scripts/e2e_image_stack.sh` +
  `deploy/e2e/docker-compose.e2e-images.yml`: Compose project `aiagent-e2eimg`,
  own Postgres (`aiagent_e2e`), Redis, volumes, networks; throw-away secrets;
  API published on `127.0.0.1:18110` only; postgres, redis, migrate, worker,
  beat and the LLM stub on an `internal: true` network (verified: the worker
  cannot reach `openrouter.ai`). The deterministic LLM stub runs from the built
  image with the script bind-mounted read-only (`create_host_path: false`); it
  may bind `0.0.0.0` only with `E2E_LLM_STUB_IN_CONTAINER=1`. `down` removes
  containers, volumes, networks and built images and fails if any remain.
- **Spec** `frontend/tests/uncertain-operation-resolution.spec.ts` (6 tests):
  notification → deep link → evidence (no secret, no sealed fields in page or
  API JSON) → cancel/confirm with note → final decision + history → reload and
  revisit via navigation → same-key replay 200 / new-key 409 / one decision /
  one audit entry by the owner → notification still single, link opens the
  settled read-only record → another user gets 404 (GET, resolve, reconcile,
  list empty, UI "Operation not found"). Failure tests: expired session
  (access token revoked, refresh token rotated away), lost response retried
  with the same Idempotency-Key (one decision, one audit entry), API race with
  two outcomes (exactly one 200, one 409) and a stale UI losing to another
  session, "Still unknown" keeps it uncertain across reload, invalid
  payload/key/id and unauthenticated requests refused (422/401/404) without a
  decision, reconcile of a non-checkable tool records `unresolved`.

### Defect found and fixed

When the session ended while a page was open, the page showed "Loading…"
forever with an empty alert (the app shell drops its frame for unauthenticated
users, the panel remounts and `useLoader` silently never fetched). Fix in
`frontend/src/lib/use-loader.ts`: once auth settles as `unauthenticated`, the
loader returns no data, not loading, and "Your session has ended. Sign in
again to continue." Unit test `frontend/tests/use_loader_signed_out.test.tsx`.
The server never accepted the decision (verified: no decision, no audit row).

### Environment and commands (development host, 2026-11-29)

Docker Compose 2.40.3; images built by `docker compose build` from the working
tree at `1188f2c` (no uncommitted changes under `app/`); Chromium via
Playwright; frontend production build (`PLAYWRIGHT_PROD=1`, `.next-e2e`).

| Step | Command | Result |
|---|---|---|
| Host-stack iteration | `scripts/e2e_stack.sh up`; `E2E_API_URL=http://127.0.0.1:8110 npx playwright test uncertain-operation-resolution` | 6 passed (after fixes below); `e2e_stack.sh down` |
| Image stack up | `scripts/e2e_image_stack.sh up` | exit 0: config check (only API published, 127.0.0.1:18110; internal network), `/health` 200, migrate exited 0, DB at `e5f7a9b1c3d4`, api/worker/postgres/redis/llmstub healthy, no egress from worker, marketplace listing seeded |
| Full suite | `E2E_IMAGE_STACK_PROJECT=aiagent-e2eimg E2E_API_URL=http://127.0.0.1:18110 PLAYWRIGHT_PROD=1 npx playwright test` | exit 0, **22 passed** (11 spec files), 0 skipped, 0 retries (1.7 min) |
| Logs | `scripts/e2e_image_stack.sh logs` | 0 error/traceback lines in all 7 services; synthetic secret in logs: 0 occurrences |
| Fixture cleanup | psql in the stack | 0 marker conversations, 0 tool_operations, 0 decisions left |
| Teardown | `scripts/e2e_image_stack.sh down` | containers=0 volumes=0 networks=0; built images removed; live `ai-agent-platform-*`, booklife and tunnel containers still up |
| Frontend gates | `npx vitest run`; `npx eslint .`; `npx tsc --noEmit` | 197 passed (30 files); 0; 0 |

First image-stack attempt failed (`llmstub` exited): the overlay used
`../../scripts/...`, but Compose resolves relative to the project directory, so
Docker created an empty root-owned `/home/ali/Desktop/scripts/e2e_llm_stub.py/`.
Path fixed, `create_host_path: false` added, and the two empty directories
removed (via a throwaway container). First host runs also failed on the
fixture's import path and too-short test Idempotency-Keys (min 16 chars); fixed
in the test tooling.

### Limitations

- Isolated services only: no real LLM provider, no real external system; the
  uncertain row is seeded (the interruption itself is covered by integration
  tests from `e9cca13`/`03c2994`), and the synthetic tool is not reconcilable,
  so the browser "Check the external system" success path is not exercised
  here.
- Frontend runs from source (`next build`/`next start` on the host); there is
  no frontend image. sandbox-worker and docker-socket-proxy not started.
- Audit entries are checked through the read-only fixture CLI (no owner-facing
  audit endpoint).
- Notifications are not marked read by resolution (by design today); the test
  asserts the existing behaviour.
- Ruff findings in `scripts/e2e_llm_stub.py` (EXE001, 2x RUF100) pre-date this
  change and were left alone.
- Development host only; not deployed, nothing pushed, live DB untouched.

## Long-term memory retrieval quality (2026-11-29)

Commit: `978cadf`. Improves the existing Phase 5 memory system in place
(no new store, no migration, no API/SDK schema change; `MemoryHit` unchanged).
Details and metrics: `docs/MEMORY_RETRIEVAL_EVALUATION.md`.

Implemented:
- Lexical retrieval: function words are filtered out of the query (`QUERY_STOPWORDS`),
  and terms of 5+ characters match as prefixes. The tsquery is still built only
  from letter/digit tokens.
- Post-fusion selection (`app/memory/selection.py`): weak tail dropped
  (< 30 % of the best score), near-duplicates removed, contradictions resolved for
  the prompt (stated > inferred > confidence > newer; open conflicts plus live
  polarity checks; number-only differences need >= 0.75 overlap; dismissed
  conflicts keep both). Recall never changes stored data.
- Permissions at recall: `recall_context_for` re-checks current project,
  workspace and organization access, failing closed to user-wide scope.
- Lifecycle: concurrent saves of one user are serialised with a
  transaction-scoped advisory lock, so no duplicate rows. Edits, restores and
  archive row-lock the memory, so each concurrent edit keeps its own version.
- Sensitive data: agent-written memory passes the server-side redactor. Text
  the user types is kept as typed.
- Vector recall: `hnsw.ef_search` = 200 for memory queries (default 40).
- Prompt safety: memory and related-project text cannot open or close the
  `<memory>` / `<related_projects>` blocks.

Evaluation (synthetic dataset, real PostgreSQL, `recall_for_prompt`, k=5;
baseline on `94ea6bb`, identical across 3 runs each):
| Metric | Baseline | After |
|---|---|---|
| Recall@5 | 0.9615 | 1.0 |
| Precision@5 | 0.4051 | 0.8590 |
| MRR / nDCG@5 | 0.9423 / 0.9473 | 1.0 / 1.0 |
| Duplicate rate | 0.0156 | 0.0 |
| Contradicted hits | 3 | 0 |
| Stale / leak / scope-violation hits | 0 / 0 / 0 | 0 / 0 / 0 |
| Hits on no-answer queries | 5.0 | 0.67 |
| Injected memory chars per query | 650.5 | 413.9 |
| Latency p50 / p95 (ms) | 13.7 / 17.0 | 11.6 / 17.0 |
Large collection (1,900 memories × 2 users, HNSW index path forced): search median 21 ms (5 runs);
the correct memory ranks first; no rows from the other user.

Defects found and fixed (each has a regression test): concurrent identical
saves could store duplicates (check-then-insert, no unique key); concurrent
edits raced on the version number; stored text could close the prompt's data
block; recall used project/workspace scope without re-checking current access;
HNSW vector recall missed an isolated true neighbour among thousands of other
users' vectors at pgvector's default `ef_search` 40 (found by the 3.12 gate's
fresh database, which used the index; reproduced on the host by forcing the index
path). Fixed with `HNSW_EF_SEARCH = 200` for memory queries. At 100 it still failed
2 of 3 runs; at 200 it passed 8 of 8.

Tests: `tests/unit/test_memory_selection.py` (11),
`tests/integration/test_memory_retrieval_quality.py` (11: semantic/keyword,
duplicates/contradictions, updates/expiry/archive/delete, permission changes,
cross-user, redaction, concurrent saves, concurrent edits, large collection, chat
worker path across conversations, goal-run project recall), and
`tests/memory_eval` (1, isolation floor).

Gates (all executed):
- 3.14 `. scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q -p no:cacheprovider`: 1978 passed, exit 0
- 3.12 `scripts/ci_local_backend.sh HEAD`: 1938 passed, 40 skipped; every CI step exit 0
- `ruff check --isolated --select E9,F63,F7 app tests scripts`: pass; `scripts/check_class_shadowing.py`: pass
- `cd frontend && npx vitest run`: 197 passed; `npx tsc --noEmit` exit 0; `npx eslint` 0 errors (14 pre-existing warnings)
- Playwright, isolated stack :8110: full suite 22 passed
- Isolated stack, real API + Celery worker: memory recall probe passed (the expected
  memory was recalled and the contradicted older fact was suppressed).

Limitations:
- The evaluation embedder is synthetic. The configured embedding model was not
  measured.
- The E2E stub embedder makes all texts similar, so precision cannot be measured
  on that stack.
- 4 semantic-only weak hits remain just inside the 0.75 distance cutoff (not retuned).
- Contradictions that neither the lexical detector nor the user has flagged
  (low word overlap) are not suppressed.
- Not deployed; no migration needed.

## Agent tool execution and integration (2026-11-29)

Commit: `7e9f8ef`. Hardens the existing tool path (registry -> BaseAgent loop ->
ToolExecutor -> idempotency ledger); no new framework, no migration, no API change.

Traced: every agent path (chat single-agent, self-review, orchestration, workflow
and goal runs, evaluations) runs tools through `BaseAgent.respond_with_tools` and
`ToolExecutor`. Already in place and unchanged: per-agent tool allowlists (offer and
execution), schema validation, approval gates (chat and workflow), timeouts, SSRF-
hardened fetch, sandboxed `code_run`, integration allowlist, durable idempotency and
uncertain-operation handling.

Gaps found and fixed:
- Org agent allowlist was checked only at send time, for the primary agent.
  Orchestration specialists and every workflow/goal step agent, fallback and
  planner choice ran unchecked. Now enforced at execution time
  (`OrganizationPolicyService.agent_policy_for_project`).
- Cancel took effect only at the next heartbeat, so another tool could start after
  a cancel. `ToolCallRecorder` now re-checks the claim before each tool start.
- No executor-wide output bound (browser, media, code output relied on each tool).
  Added `MAX_TOOL_OUTPUT_CHARS` = 16,000 for the model, ledger and event log.
- A tool returning a non-string was reported as success; now a failure.
- No limit on tool calls per model turn; now 8 (the rest are answered "not executed").
- Failures reached the model unlabelled; now marked as failed.
- No tool metrics; added `aiagent_tool_calls_total`,
  `aiagent_tool_execution_duration_seconds`, `aiagent_tool_dispatch_duration_seconds`.

Tests: `tests/integration/test_agent_tool_execution.py` (11 tests, real worker, real
PostgreSQL, scripted LLM): multi-tool completion, unauthorized tool, malformed
arguments/results, large output, round cap, cancel fencing, org policy (chat,
orchestration, workflow), cross-user isolation, metrics. Against the pre-change code,
8 fail (one per new behaviour) and 3 pass (regression guards). Approval and resume,
idempotent side effects after recovery, uncertain operations, browser, sandbox
timeout/cancel and research are covered by their existing suites (test_tool_approvals,
test_workflow_approvals, test_tool_idempotency, test_uncertain_operation_resolution,
test_browser_automation, test_sandbox_*, test_research_lab, test_code_environment),
all inside the gates below.

Benchmark (`scripts/bench_agent_tools.py`, aiagent_e2e, scripted LLM, local
embedder, no network; 40 tasks of 2 rounds / 4 tool calls):
| Measure | p50 | p95 |
|---|---|---|
| Executor dispatch overhead | 0.006 ms | -- |
| calculator / current_datetime via executor | 0.013 / 0.007 ms | 0.015 / 0.008 ms |
| memory_search (30 memories) | 49.7 ms | 59.9 ms |
| Agent task completion | 403 ms | 441 ms |
| Memory recall per task | 39.3 ms (9.8 % of task) | 50.5 ms |
Outcomes: 40/40 completed; 120 ok and 40 failed tool calls (the deliberate `1 / 0`
call, 25 %); 0 timeouts, 0 errors, 0 replays. No platform bottleneck was demonstrated,
so no tuning was done. The time is DB round-trips and per-event commits, which are
kept for durability.

Gates (all executed):
- 3.14 `. scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q -p no:cacheprovider`: 1989 passed, exit 0. A first run had 1 failure (`test_metrics_endpoint_requires_the_exact_token`): leftover rows from a benchmark run against aiagent_test. The script was then retargeted to aiagent_e2e; the rerun is clean.
- 3.12 `scripts/ci_local_backend.sh HEAD`: 1949 passed, 40 skipped; every CI step exit 0
- `ruff check --isolated --select E9,F63,F7 app tests scripts` and `scripts/check_class_shadowing.py`: pass
- Frontend (unchanged): vitest 197 passed; `tsc --noEmit` exit 0; eslint 0 errors (14 pre-existing warnings)
- Playwright, isolated stack :8110: 21 passed, 1 failed:
  `uncertain-operation-resolution.spec.ts:98`, which fails at line 164 (settled
  item not found after sidebar navigation). It is pre-existing: it fails the same
  way with this commit's `app/` stashed (HEAD `12755c0` backend), and it passes
  when run alone. It is order-dependent and not yet fixed.

Limitations:
- An earlier benchmark run, before the script was made offline, sent about 210
  embedding requests with synthetic text to the configured OpenRouter embedding
  endpoint. The script now installs a local embedder and blocks the provider
  transport. No other external calls were made.
- The policy is read once per attempt; a change takes effect at the next attempt.
- Real browser targets, real integrations and real model behaviour were not
  exercised (scripted LLM, isolated services only).
- Not deployed.

## Playwright stabilization and agent tool verification (2026-11-29)

Commits: `4f4f7b0` (workflow/goal tool cancel fencing + tests), `9d05c75`
(chat navigation race fix + regression spec). Base: `cf16c40`. No migration,
no API change. Not deployed.

### `uncertain-operation-resolution.spec.ts:98` -- root cause and fix
- Not a test-data or ordering problem. 5 consecutive full runs on an idle host
  passed 22/22. It failed once the host was loaded (backend suite running at
  the same time): line 164 timed out waiting for the settled item.
- The trace shows the `/operations` RSC fetch at 77499 ms, then `/chat/208` at
  77526 ms. `chat-app.tsx` auto-opened the newest conversation with
  `router.push('/chat/<id>')` once the conversation list loaded, and it checked
  only `window.location.pathname === '/chat'`. The App Router changes the URL
  only when a navigation commits, so a sidebar link clicked while the list was
  loading was overridden. The seeded operation's conversation gives this user
  a conversation, and a slow list response opens the window. A real user hits
  the same race by clicking quickly.
- A first attempt with native `history.replaceState` was refuted by the new
  spec: in Next 16.4.6 the router-integrated call also drops the pending
  navigation. The fix is to auto-open in state only; the URL stays `/chat`.
  Explicit selection and "new chat" still navigate to `/chat/<id>`.
- Regression spec `frontend/tests/chat-auto-open-navigation.spec.ts` holds the
  list response until the click, so the race is deterministic. It fails on the
  old code and passes on the fix. Its second test checks that auto-open still
  works; it does not tell the old code from the new.
- No sleeps, retries or weakened assertions. The failing spec is unchanged.

### Agent tool execution: verification and one defect fixed
- Defect (fixed in `4f4f7b0`): workflow and goal runs checked cancel only
  between waves, so a running step kept starting tools after the user
  cancelled. With the fix stashed, the new test saw all 3 tools run after the
  cancel. Now `_EvidenceRecorder.started` re-reads the run's status and attempt
  under `db_lock` before every tool, in steps and in verification remediation.
  A cancelled or taken-over run stops the worker without writing to the run;
  pause still takes effect at the next wave. Parallel steps all settle before
  a stop or crash is raised.
- Org allowlist, new tests: goal planner menu (forbidden agents not offered),
  plan naming a forbidden agent (fails, no step runs), provider-failure
  fallback, review-rejection fallback, and verification remediation (stopped,
  `agent_not_permitted`). All 5 fail when the policy predicate is replaced by
  allow-all. Chat primary, orchestration and workflow steps were covered by
  `7e9f8ef`.
- Agent path with isolated seams: `web_search` (research_agent, provider HTTP
  call faked) and `browser` (browser_agent, browser worker faked; the action
  is recorded as `requested_by=agent` in a `conv:*`-scoped session) run through
  the real chat worker, BaseAgent and ToolExecutor.
- Output bound, malformed results, round cap, model-visible failure labels,
  chat cancel fencing and metrics: covered by the `7e9f8ef` tests, re-run in
  the gates below.
- Benchmark reproducibility: `scripts/bench_agent_tools.py --tasks 40` run
  twice on aiagent_e2e. Outcome counts were identical: 120 ok, 40 failed (the
  deliberate `1 / 0`), 0 timeout, 0 error, 0 replay, failure rate 0.25.
  Latencies were not compared: both runs shared the host with the test suites.

### Gates
All executed on the committed code (`9d05c75`; the backend is identical to `4f4f7b0`):
- 3.14 `. scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q -p no:cacheprovider`:
  1997 passed, exit 0. Took 31 min because the host was I/O-bound (swap 3/4 GiB)
  with the 3.12 gate running at the same time.
- 3.12 `scripts/ci_local_backend.sh cf16c40`: 1957 passed, 40 skipped (Node SDK /
  Docker-image tests, as before); ruff, workflow, shell, migration safety gate
  (0 files) and migrations upgrade / check / downgrade -4 / upgrade all exit 0;
  SDK/CLI/MCP 38 passed.
- `tests/integration/test_agent_tool_execution.py`: 19 passed (11 earlier + 8 new).
- Frontend: vitest 197 passed (exit 0); `tsc --noEmit` exit 0; eslint 0 errors,
  14 pre-existing warnings (exit 0).
- Playwright, isolated stack :8110 (`E2E_API_URL=http://127.0.0.1:8110 npx playwright test`):
  two consecutive full runs, 24 passed each, exit 0. Both ran while the
  3.14 suite was loading the host, the condition that exposed the failure.
  Different scheduling (`--workers 2 --repeat-each 2` over the uncertain-ops,
  chat-navigation and responsive specs): 20 passed. An earlier pair of full
  runs failed only in the new spec's own `networkidle` wait, which never
  settles with an open SSE stream; the spec was corrected before the counted runs.

### Limitations
- NOT DONE: sandbox (`code_run`) and integration tools (`integration_call`,
  `integration_run_tool`) are not exercised through the real agent loop. No
  built-in agent offers the integration tools (custom agents only), and
  `code_run` needs a cloned code workspace. Existing coverage is lower level:
  integration tools through `ToolExecutor` with the approval gate and
  idempotency ledger (`tests/api/test_integration_agent_tools.py`), and sandbox
  execution in the `test_sandbox_*` suites. The `test_code_environment` agent
  run patches `respond_with_tools`, so it is not the agent tool path. This is
  the next checkpoint.
- Approvals, retries, recovery and side-effect idempotency: no new behaviour.
  They rely on their existing suites (`test_tool_approvals`,
  `test_workflow_approvals`, `test_tool_idempotency`,
  `test_uncertain_operation_resolution`, `test_goal_execution_reliability`),
  inside the gates below.
- Real browsers, real search providers, real integrations and real model
  behaviour were not used.
- During this session one targeted pytest run collided with a running full
  suite on aiagent_test (TRUNCATE deadlock). That full run was stopped and
  discarded; the gate below is a clean rerun.

## Test-suite database cleanup and an approval-gate cancel defect (2026-11-29)

No migration, no API change, no deployment, no host or live-data change.

### Why full runs were slow -- measured, not assumed
- The premise was checkpoints from the migration tests' `DROP DATABASE`.
  That cost is real (below), but it was not what dominated. Sampling
  `pg_stat_activity` during a full 3.14 run: 38 of 40 samples were the per-test
  cleanup `TRUNCATE <43 tables> RESTART IDENTITY CASCADE` waiting on
  `IO/DataFileImmediateSync`. Host `/proc/pressure/io`: `full avg10=78`.
  `checkpoints_req` did not move during that run. TRUNCATE gives every table and
  index in the cascade a new file, and PostgreSQL 16 fsyncs every rebuilt index.
  `tests/conftest.py` runs it before AND after every test that commits.
- Migration tests: each of the 3 created and dropped a database
  (`aiagent_migtest_<random>`). Measured on the shared development server: every
  `DROP DATABASE` requested a checkpoint (`checkpoints_req` 38 -> 41 over 3
  create/drop pairs). The first pair took 8.3 s, later ones 0.16 s. The cost
  depends on how much the whole server, live database included, has left unflushed.

### Changes
- `migration_tests/test_execution_event_archive_migration.py` (`scratch_db`,
  shared by all three migration tests): one dedicated database `aiagent_migtest`,
  created once if missing and never dropped. Every test starts AND ends with a
  reset: drop every non-system schema (CASCADE: tables, enum types, the `vector`
  extension, `alembic_version`), then recreate `public` owned by
  `pg_database_owner` with `USAGE` for `PUBLIC`. That is the state
  `CREATE DATABASE` gives from template1. The reset asserts it left nothing
  behind. A session advisory lock serializes concurrent runs. Teardown ends
  stray connections from a failed test, but not a run queued on the lock. The
  whole Alembic chain still runs into an empty database, so the coverage is
  unchanged. A schema per test was rejected: the tests' catalog queries filter
  by table name only, `aiagent_test.public` holds the same tables, and the
  migrations assume `public`.
- `tests/conftest.py` `_truncate_test_data`: computes once the TRUNCATE's
  foreign-key closure and the sequences it restarts. If every table in that
  closure is already empty, it restarts those sequences with
  `setval(seq, start_value, false)` and skips the TRUNCATE. That is the same end
  state, with no new files and no fsync. If any table in the closure has rows,
  the original TRUNCATE runs unchanged. The original TRUNCATE also runs if a
  listed table is missing, so the error is reported as before. `DELETE` was
  rejected because 7 tables have tombstone triggers on delete.
- Defect fixed, `app/workers/approval_gate.py` and `app/workers/tasks.py`:
  cancelling a chat execution while a tool approval is pending expires the
  approval. The gate reported that as "no answer in time". The worker then
  appended `approval_resolved` and `tool_failed` AFTER `execution_cancelled`
  and ran one more model round for the stopped run, before its guarded final
  write discarded the result. `ExecutionApprovalGate` now takes the claim's
  `recovery_count` and calls `ExecutionProgress.assert_owned` when the wait
  ends. A cancelled or re-queued attempt then stops with `ExecutionLeaseLost`
  and writes nothing. This is the same fence `ToolCallRecorder.started` and
  `ReplyStreamRecorder` already use. Found because
  `test_another_user_cannot_decide_and_cancel_while_waiting_sends_nothing`
  failed 4 of 6 times on a lightly loaded host. It passed 12 of 12 after the fix.
- Also committed: the earlier uncommitted work on agent sandbox and integration
  tools. `code_run`/`integration_run_tool` stop a sandbox run their waiter
  abandoned (`stop_sandbox`, `await_sandbox`). `code_run` gets an execution
  timeout that covers its wait. `.git` files are excluded from code
  workspaces. The conversation organization subquery is explicitly correlated,
  with a regression test. `tests/integration/test_agent_sandbox_integration_tools.py`
  covers 14 scenarios through the real agent loop. This resolves the
  "NOT DONE" limitation in the previous section, within that file's stated
  doubles: scripted LLM, scripted `docker` CLI, faked `safe_http`.

### Evidence (development host, 2026-11-29)
- Migration tests, 3.14: `pytest migration_tests`: 12 passed in 15.6 s, exit 0.
  `checkpoints_req` 38 -> 38.
- Recovery: (1) a leftover full head schema plus a stray schema (104 tables)
  was reset, and the test passed with 0 objects left behind. (2) An injected
  failure, with another connection holding `ACCESS EXCLUSIVE` on `executions`,
  left 0 objects and 0 connections behind. (3) Databases on the server before
  and after: `aiagent`, `aiagent_e2e`, `aiagent_test`, plus the new
  `aiagent_migtest`. Nothing else was touched.
- Cleanup equivalence: after a committing subset (39 passed), no table had live
  rows, 87 sequences were restarted, and only `billing_plans_id_seq` (seeded
  reference data outside the TRUNCATE closure, which the old cleanup did not
  touch either) was advanced.
- Gate regression tests (`tests/integration/test_tool_approvals.py`): cancel
  during the wait -> `ExecutionLeaseLost`, no `approval_resolved`. With the
  fence removed, this test fails (`DID NOT RAISE`). An owned execution still
  resolves (`(True, "approved")`). File: 7 passed. Related suites
  (sandbox/integration agent tools, tool and workflow approvals, agent tool
  execution, tool/task/key idempotency, uncertain operations): 105 passed.
- Full 3.14 with the new cleanup, before the gate fix: 2013 passed in 1182.8 s,
  exit 0, `checkpoints_req` 41 -> 41. The comparable run with the old cleanup
  was stopped unfinished at 1360.8 s. Both ran while a 3.12 run was loading the
  same disk, so the wall times are not a clean A/B. The `TRUNCATE` waits
  disappeared from the samples, and IO pressure fell from 78-82 to about 15.
- An orphaned 3.12 run (old fixture, old cleanup; its wrapper script had been
  killed) was left to finish and its output captured: 1 failed (the gate
  defect above), 1972 passed, 40 skipped, 2875 s.
- Final gates on the committed tree (file hashes checked unchanged across both runs):
  - 3.14 `. scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q -p no:cacheprovider -rs`:
    2015 passed in 1601.5 s, exit 0, `checkpoints_req` 41 -> 41.
  - 3.12 `scripts/ci_local_backend.sh HEAD` (Python 3.12.15): ruff E9/F63/F7,
    workflow consistency, shell parse, migration safety gate, and migrations
    upgrade / check / downgrade -4 / upgrade all exit 0. Tests: 1975 passed,
    40 skipped (the same Node SDK / Docker-image / systemd skips as before),
    0 failed. SDK/CLI/MCP: 38 passed. Script exit 0, 1537 s.
  - The two gates ran at the same time on one disk, so the wall times include
    that contention.

### Limitations
- The cleanup shortcut helps only when the cascade set is empty. The "after"
  cleanup of a test that committed rows still pays the full TRUNCATE.
- Full-suite wall time on this host is still dominated by test work and disk
  contention. The historical ~110 s figure does not hold for the current
  ~2000-test suite.
- `aiagent_migtest` persists on the development server (empty between tests).
  CI creates it inside its throwaway service container.
- Real browsers, providers, containers and integrations were not used.

## Safe parallel backend test execution (2026-11-29)

Opt-in `pytest -n N` (pytest-xdist 3.8.0, hash-pinned in `requirements-dev.lock`; test tooling only, not in the production image). Serial `pytest tests migration_tests` is unchanged and remains the CI default.

### Isolation model (`tests/worker_isolation.py`)
| Resource | Serial | Worker `gwK` |
|---|---|---|
| Test database | `aiagent_test` | `aiagent_test_gwK` (created once under an advisory lock, `alembic upgrade head` on first use, never dropped) |
| Migration scratch DB | `aiagent_migtest` | `aiagent_migtest_gwK` (own advisory lock domain, so workers never wait on each other) |
| Redis cache / broker | 14 / 15 | `2+2K` / `3+2K` (live 0/1 and E2E 12/13 are untouched) |
| Files | per-test `tmp_path` | unchanged (already per test) |

- Hard cap of 5 workers (Redis index budget); more is refused, not silently shared. Parallel mode also refuses unless `DATABASE_URL` names `aiagent_test`.
- Crash/interrupt recovery: each worker truncates the tables owned by the per-test cleanup (`_TEST_TABLES`) once at start if any row is present. Migration-seeded reference rows (e.g. `billing_plans`) are kept. The migration scratch DB is already reset before and after each test.
- A first attempt truncated every table and wiped `billing_plans`: 25 failures ("Plan not found"). Fixed by limiting the cleanup to `_TEST_TABLES`; the later runs below include that fix.

### Measurements (development host, 12 cores, 14 GiB RAM, NVMe; identical selection `tests migration_tests`, host Python 3.14)
| Run | Wall | Result |
|---|---|---|
| serial | 940.9 s (15m41s) | 2023 passed |
| `-n 2` | 628.8 s | 2023 passed (1.50x) |
| `-n 4` run A | 415.0 s | 2023 passed (2.27x) |
| `-n 4` run B | 343.3 s | 2023 passed (2.74x) |
| `-n 4` first run (creates worker DBs) | 296.9 s | 2023 passed |

Per-test JUnit outcomes of serial, `-n 2` and both `-n 4` runs are identical (2023 passed, none skipped, none different). Host load at `-n 4`: minimum MemAvailable 7.7 GiB, swap never above ~1.7 GiB used, at most 10 client connections on the 100-connection PostgreSQL server, I/O pressure (some, avg10) median ~10, max ~17. `-n 4` is the documented default; no larger value was benchmarked because Redis indexes cap at 5 and the disk is already the bottleneck.

### Python 3.12 CI-equivalent gate (`scripts/ci_local_backend.sh`, throwaway containers)
- Serial: exit 0, 1983 passed / 40 skipped, 1100.6 s tests (wall 1126 s); SDK/CLI/MCP 38 passed.
- `PYTEST_WORKERS=4`: exit 0, 1983 passed / 40 skipped, 272.9 s tests (wall 290 s); SDK 38 passed. The skip lists are identical (missing images/node/systemd in the container).
- Also: ruff E9/F63/F7 clean, workflow verification PASS, shell syntax OK, migration upgrade/check/downgrade -4/upgrade OK, `pip check` clean on 3.12.
- Host Python 3.14: SDK tests 38 passed.

### Crash check
A committed `users` row was planted in `aiagent_test_gw0`, then `gw0` was SIGKILLed mid-run (`tests/integration`, `-n 4`). xdist reported the crash and replaced the worker (that one test failed, as expected for a killed test, 466 others passed). Afterwards a fresh `gw0` start found 0 rows and the serial DB was untouched.

### Limitations
- Worker databases persist on the dev server (like `aiagent_migtest`); drop them manually if unwanted.
- Speed-up is bounded by disk I/O and the Docker-CLI tests; it is 2.3-2.7x at 4 workers, not linear. Timings vary by run (415 s vs 343 s).
- Only 4 workers were gated; 5 is permitted but unmeasured.
- Tests that use the real Docker daemon use unique names, but share the daemon with other workers.
- `ci.yml` is unchanged (still serial); no remote exists, so hosted CI has not run this.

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
scripts/e2e_image_stack.sh up                        # disposable image stack, 127.0.0.1:18110
  (cd frontend && E2E_IMAGE_STACK_PROJECT=aiagent-e2eimg E2E_API_URL=http://127.0.0.1:18110 PLAYWRIGHT_PROD=1 npx playwright test)
scripts/e2e_image_stack.sh logs && scripts/e2e_image_stack.sh down
scripts/ci_local_backend.sh                          # ci.yml backend job on 3.12
PYTEST_WORKERS=4 scripts/ci_local_backend.sh         # same, parallel
. scripts/testenv.sh && .venv/bin/python -m pytest tests migration_tests -q -n 4   # parallel on 3.14
.venv/bin/python scripts/bench_event_retention.py    # with scripts/testenv.sh; throwaway DB
scripts/ci_docker_tests.sh                           # ci.yml docker-tests job
python scripts/dependency_report.py --fail-on high   # pip-audit + npm audit on the locks
node extension/scripts/verify_chrome.mjs http://127.0.0.1:8110          # stack up
.venv/bin/python extension/scripts/verify_firefox.py http://127.0.0.1:8110
scripts/desktop_release_build.sh HEAD https://app.test:8443 .release/desk
scripts/frontend_release_build.sh HEAD https://api.test:8444 .release/fe
scripts/desktop_deb_verify.sh .release/desk/*.deb .release/fe             # disposable container
PYTHONPATH=sdks/python .venv/bin/python -m pytest sdks/python/tests tests/integration/test_sdk_e2e.py tests/integration/test_ts_sdk_e2e.py -q
```

## Production readiness: final gap closure (2026-12-01)

Local only: no push, deploy, production access or host change. The live
`aiagent` database was not touched.

### Code-level blocker closed: full migration rollback was never verified

CI and `scripts/ci_local_backend.sh` only ran `alembic downgrade -4`, so
downgrades of the older 47 revisions were never run. Checked on a disposable
`aiagent_rollback_check` database in the development Postgres (created, then
dropped):

| Step | Result |
|---|---|
| `alembic upgrade head` (empty -> `e5f7a9b1c3d4`, 51 revisions) | exit 0 |
| `alembic downgrade base` | exit 0; only `alembic_version` left (1 table) |
| `alembic upgrade head` again | exit 0 |
| `alembic check` | exit 0, "No new upgrade operations detected." |

Change: the `ci.yml` backend migration step and `ci_local_backend.sh` now run
`upgrade head, check, downgrade base, upgrade head, check`, so every
revision's downgrade is exercised on each run.
Regression: `pytest migration_tests tests/unit/test_migration_gate.py
tests/unit/test_code_logic.py tests/unit/test_dependency_report.py
tests/unit/test_ci_workflows_parse.py` -> **103 passed**. YAML parses; `bash -n` clean.
Limitation: this checks schema rollback on an empty database only. Downgrades
that drop tables lose their data by design (for example `c2a4e6f8b1d3`), so
production rollback is still restore-from-backup (§5), not a downgrade.
Hosted CI: NOT RUN (no remote).

### Remaining production blockers (re-checked against the repository)

No other open blocker can be fixed in code without an approval. All of these
remain **open**:

| # | Blocker | Implemented | Locally tested | Independently verified | Deployed |
|---|---|---|---|---|---|
| 1 | CI never ran (no remote) | yes (workflows) | yes (`ci_local_backend.sh`) | no | n/a |
| 2 | Migration not rehearsed on production data/size | n/a | synthetic up to 1M rows (§4) | no | no |
| 3 | No production backup key; no scheduled, monitored encrypted backups | yes (`backup_crypt`, key-id check) | yes (§6) | no | no |
| 4 | Existing live backups unencrypted (one 664 dump) | plan only (§13.5) | n/a | no | no |
| 5 | Deployed images predate fixes (instance-scoped reaper, alerting) | yes | yes | no | **no** |
| 6 | Host memory pressure / instability (§13.6) | n/a (host) | measured | no | no |
| 7 | Android / iOS builds unverified (no JDK 21 jlink, no Xcode) | client code | no | no | no |
| 8 | C4 confinement proven on dev host only | yes | yes (dev host) | no | dev host only |
| 9 | Firefox extension CORS policy | needs decision | Chrome only | no | no |
| 10 | Windows/macOS installers and signing | no | no | no | no |

Verdict unchanged: **NOT PRODUCTION-READY.** Items 1-5 are critical and need
your approval (remote hosting, production read access, key custodians, a
deploy window).

---

## 20. Production deployment, backups, release builds and hosted CI (2026-12-29)

This section supersedes the status of the 2026-11-21 blocker list above for the
development host. All work was performed on the development host; no other
host or production data was touched.

### 20.1 Live production deployment: PASS

Rolled out from committed revision `f5e9151` with the production overlay:

```
BACKUP_KEY_FILE=/home/ali/.config/aiagent/backup.key \
BACKUP_DIR=/home/ali/aiagent-backups \
RELEASE_VERSION=f5e9151 RELEASE_COMMIT=$(git rev-parse HEAD) \
scripts/deploy.sh --env-file .env --environment production --backup --health-timeout 180
```

Exit code 0. Evidence after rollout:

| Item | Verified state |
|---|---|
| Containers | `api-1` healthy, `worker-1`/`worker-2` healthy, `beat-1`, `postgres-1` healthy, `redis-1` healthy, `docker-socket-proxy-1` healthy, `sandbox-worker-1` healthy; migrate exited 0 |
| Rollout order | `docker-socket-proxy` started before `sandbox-worker`; service list captured once before the loop (no SIGPIPE under `pipefail`) |
| Image labels | `api`, `worker`, `beat`, `sandbox-worker` all `f5e9151` / `f5e91512f71d79800bd7bcca7abae762be7261a9`; runtime image carries `pypdf 7.2.0` and updated Debian security packages |
| Health | `GET http://127.0.0.1:8001/health` 200 `{"status":"ok"}`; `/ready` 200 with database/redis/broker ok |
| Migration | single head `d7f9b1c3e5a8`; `pg_stat_statements` extension present and queryable |
| Production config | `ENVIRONMENT=production`, loopback-only API bind, `TRUSTED_HOSTS=localhost,127.0.0.1`, `CORS_ALLOWED_ORIGINS=http://localhost:3001`, `/docs` 404, `/metrics` requires bearer token (401 without / 200 with) |
| Reaper | runs on schedule from `sandbox-worker`; latest passes `errors: 0` |

### 20.2 Backup and restore: PASS (live, encrypted)

| Item | Verified state |
|---|---|
| Key | `/home/ali/.config/aiagent/backup.key` (dir 0700, file 0600), `key_id` `4070f16c90fc3b49`, outside repository/build context |
| Backup sets | `/home/ali/aiagent-backups` contains verified encrypted sets (including pre-deploy `aiagent_20261229T080050Z` and final pre-deploy `aiagent_20261229T090127Z`); read-only mount at `/var/lib/ai-agent/backups` in API/worker |
| Scheduling | nightly user cron at 03:15 and pre-deploy backup; `scripts/deploy.sh --backup` produced a verified set |
| Alert status | API reports `configured=True, verified=True, encrypted=True, artifacts=2` |
| Restore | `scripts/restore.sh verify` restored live set into a temporary staging DB and passed (113 tables, 79 users; staging DB dropped); `scripts/restore.sh files` extracted into a temporary directory and passed |
| Plaintext cleanup | old unencrypted dumps in `../backups/aiagent_pre_*.dump*` shredded; unrelated scratch backups preserved |

Remaining owner action: copy the key into an organisation secret manager and
two sealed offline copies in separate physical locations (§6, §20.5).

### 20.3 Sandbox C4 re-check: PASS (read-only probe)

`docker run --rm --network none --security-opt apparmor=docker-sandbox alpine:latest ...`
showed host-side `/proc/<pid>/attr/current` = `docker-sandbox (enforce)` and
`Seccomp: 2`. No AppArmor profile, host service or kernel setting was changed.
Full worker-path evidence remains in `C4_PRODUCTION_READINESS_REPORT.md`; the
"C4 status" in `CLAUDE.md` documents the exact scope and limitations.

### 20.4 Tests, builds and CI

| Item | Result |
|---|---|
| Backend full suite (earlier in campaign, Python 3.12 image target) | 2028 passed, 40 skipped (Docker-CLI tests run separately), exit 0 |
| Targeted post-change tests (`test_sandbox_hardening.py`, `test_ops_observability.py`, `test_billing_admin_marketplace.py`) | 85 passed, exit 0 |
| PDF/document regression tests after pypdf 7.2.0 (`test_file_inspection_and_storage.py`, `test_research_logic.py`, `test_files.py`, `test_research_lab.py`) | 63 passed, exit 0 |
| SDK / CLI / MCP | 81 passed, exit 0 |
| Frontend | `npx tsc --noEmit` exit 0; lint 0 errors (3 warnings); vitest 37 files / 217 tests passed; production build exit 0 |
| Clients | desktop 40/40, mobile 3/3, extension 21/21 |
| Static guards | `scripts/check_class_shadowing.py` clean; `bash -n` all scripts clean; `python scripts/ci_verify_workflows.py` PASS (3 workflows); `python scripts/ci_check_action_refs.py` PASS; `git diff --check` clean |
| Release images | `scripts/build_release_images.sh f5e9151 0.1.1` exit 0; `.release/images-f5e9151/release.json` (image id `sha256:fef282f48309a3dc6734fc4610116b87e16a70f9c1c0c4a838ce000c0d63c604`, lock-installed set matches exactly) |
| Image vulnerability gate | Trivy v0.70.0 locally on `aiagent-api:cvecheck` (final Dockerfile + locks): exit 0, 0 HIGH/CRITICAL fixable findings; the hosted `images` job failure was fixed by `f5e9151` (`apt-get upgrade` in runtime stage, pypdf 7.1.0 -> 7.2.0) |
| Frontend release build | `scripts/frontend_release_build.sh cba8db5 https://api.test:8444` exit 0; `.release/frontend-cba8db5/release.json` |
| Linux desktop `.deb` | `scripts/desktop_release_build.sh cba8db5 https://app.test:8443` exit 0; `.release/desktop-cba8db5/ai-agent-platform-desktop_0.1.0_amd64.deb` sha256 `15dd44d3d8dfe905be414d8b27e85c7b70a8e654716e3c8fa9f5a23d1bf0b7bf` |
| Android debug APK | built locally with user-level Temurin JDK 21 and Android SDK 35 (unsigned debug artifact, git-ignored) |
| Hosted CI | repository pushed to `asadov-dev1/AI-Agent-Platform` (`main`); Trivy action pin fixed to `v0.36.0` (`00a8c5a`) after the first run found the old pin's nested `setup-trivy@v0.2.1` missing; final CI status: see §20.6 |

### 20.5 Remaining blockers (external/owner actions)

| # | Blocker | Why it cannot be closed in code here |
|---|---|---|
| 1 | Offline backup-key custody | requires secret manager and two sealed physical/offline copies held by custodians |
| 2 | Public HTTPS origin, TLS reverse proxy and production frontend serving | live API is loopback-only on this development host; no public hostname/certificate/value was provided |
| 3 | Live Stripe credentials | `BILLING_PROVIDER=disabled`; hosted checkout cannot be enabled or tested without real keys/webhook |
| 4 | External alert delivery | `ALERT_WEBHOOK_URL`/`ALERT_WEBHOOK_SECRET` unset; alerts only log/store |
| 5 | Signed/store client distribution | Android keystore, Apple certificates/profiles/notarisation and Windows code-signing certificate absent; CI produces unsigned/debug/simulator artifacts |
| 6 | Hosted deploy job | GitHub `production`/`staging` Environments, required reviewers, `DEPLOY_ENABLED` and deploy host/SSH secrets are not configured |
| 7 | Other hosts | C4 AppArmor enforcement is only verified on this development host; any other host must repeat install and verification |

Host memory pressure (swap and Docker/Celery heartbeat stalls observed in
November) remains a host-level operational risk for the owner to address.

### 20.6 Hosted CI final status

Hosted CI run `52486909686` on `f5e9151` passed 12 jobs (`docker-tests`,
`client-unit-tests`, `secrets-scan`, `browser-e2e` playwright / extension-chrome /
extension-firefox, `frontend`, `images`, `desktop-windows`, `desktop-macos`,
`ios-simulator-build`, `android-build`) and failed two: `backend` (Tests step,
exit 1) and `browser-e2e (desktop-deb)` (Linux desktop `.deb` lifecycle step,
exit 2). Job logs require GitHub authentication, so the next run adds
annotations with the pytest tail and desktop verification logs.

Local reproduction and fixes:
- Clean checkout of `f5e9151` with the CI environment (no `.env`) and Python
  3.12 test image: `2032 passed, 36 skipped`, exit 0. Node-dependent SDK tests
  pass; the remaining environment-specific difference on the hosted runner is
  covered by the new failure annotation.
- `scripts/desktop_deb_verify.sh` passes end to end after exporting
  `TRUSTED_HOSTS=api.test,localhost,127.0.0.1` for the isolated API (a
  developer-host `.env` with production settings otherwise rejects
  `api.test`), extending the CDP page-target wait to 90 s, and dumping
  `app.log`/container output when sign-in fails: install, sandbox mode 4755
  root, unresolved libs 0, desktop entry, sign-in twice (`signed in, stable`),
  upgrade 0.1.1, user data preserved, purge clean, exit 0.

The follow-up commit re-runs hosted CI with these fixes and diagnostics; its
result is recorded here after completion.

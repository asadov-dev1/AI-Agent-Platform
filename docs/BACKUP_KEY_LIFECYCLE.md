# Backup Encryption Key Lifecycle

Status: **production key provisioned on the development host on 2026-12-29;
external/offline custody is still a manual owner action.** The current key is
stored outside the repository at `/home/ali/.config/aiagent/backup.key`
(owner-only directory `0700`, key file `0600`), with non-secret `key_id`
`4070f16c90fc3b49`. Backups are written outside the Docker build context to
`/home/ali/aiagent-backups` and mounted read-only at `/var/lib/ai-agent/backups`
for freshness reporting. A user crontab runs the encrypted backup nightly at
03:15 local time, and `scripts/deploy.sh --backup` takes a verified encrypted
backup before every rollout.

The `key_id` is safe to record; the key material must never enter the
repository, containers, images, logs, CI variables or backup directory. The
remaining external steps are the secret-manager copy and two offline copies in
separate physical locations (§3).

## 1. What the key protects

`scripts/backup.sh` encrypts every artifact (`.dump.enc`, `.files.tar.gz.enc`) with
`app/maintenance/backup_crypt.py` (format `AIBK1`: scrypt-derived AES-256-GCM,
chunked and authenticated; truncation, reordering and bit flips fail closed).
The backups contain every user record, password hash, encrypted integration
credential and uploaded file. Whoever holds the key file and a backup holds the
platform's data. Without the key, the backups cannot be recovered (by design).

Facts the procedure relies on (verified in code and tests):

- The key file is a passphrase file (`genkey` writes 96 hex chars, mode 0600).
  `load_passphrase` refuses files readable by group/others and passphrases under 24 bytes.
- The passphrase is read from a file only, never from argv or the environment.
- `keyid` prints a non-secret 16-hex fingerprint (HMAC-SHA256 of a fixed label).
  Since 2026-11-21 `backup.sh` records it in each manifest as `key_id`, and
  `restore.sh` refuses a key whose id does not match (rc 2, before decrypting).
  Older sets have no `key_id`; for those the AES-GCM tag still rejects a wrong key.

## 2. Roles

| Role | May | May not |
|---|---|---|
| Backup host service account (runs `backup.sh`) | read the **current** key file | read retired keys; write keys |
| Key custodians (2 named people) | hold offline copies; perform rotation/recovery | act alone on rotation (two-person rule) |
| Restore operator | use a key **for the duration of a restore**, on the restore host | keep a copy afterwards |
| Application containers (api, workers) | nothing: they never see the backup key | — |

## 3. Provisioning (first key) — requires approval

1. On an offline or trusted admin machine, with two custodians present:
   `python -m app.maintenance.backup_crypt genkey ./backup-<yyyymm>.key`
2. Record the id: `python -m app.maintenance.backup_crypt keyid --key-file ./backup-<yyyymm>.key`
   (the id may be written down anywhere; the key may not).
3. Primary copy → the organisation's secret manager (e.g. Vault/KMS-backed
   secret, cloud Secret Manager) as an opaque secret, access policy limited to
   the backup host's identity and the custodians, with access audit logging on.
4. Offline copies → two sealed copies (printed or on encrypted USB) in two
   physically separate locations, each labelled with key id and creation date only.
5. Install on the backup host only: materialise from the secret manager to
   `/etc/aiagent/backup.key`, owner = backup service account, mode 0400, on a
   filesystem that is **not** backed up by the same backup job and not inside
   the Docker build context or repository.
6. Destroy the working copy from step 1 (`shred -u`).
7. Verify: run `backup.sh`, then `restore.sh verify` **on a disposable server**
   (`scripts/restore_drill.sh`), and confirm the manifest's `key_id` matches step 2.

Never: commit a key; put it in `.env`, compose files, images, CI variables
visible to PR builds, tickets or chat; pass it as an environment value.

## 4. Access restrictions

- The key file and the backups must not share a storage location or a set of
  credentials. Off-site backup storage must not be able to read the key.
- Secret-manager access is logged; review the log monthly and after every incident.
- The backup host's key path is excluded from the file backup set.

## 5. Rotation

When: yearly; immediately when a custodian leaves, a host holding the key is
compromised or suspected, or the key may have been exposed.

1. Generate and store the new key as in §3 (steps 1–4), recording its id.
2. Replace `/etc/aiagent/backup.key` on the backup host with the new key.
3. Run `backup.sh` immediately and verify the new set on a disposable server.
   Its manifest's `key_id` must be the new id.
4. **Keep the old key** (secret manager + offline copies, marked RETIRED with its
   id) for as long as any set encrypted with it is retained: at least
   `BACKUP_RETENTION_DAYS` plus any off-site/archive retention. Identify those sets
   by `key_id` in their manifests (or, for pre-key-id sets, by date).
5. When no retained set uses the old id, destroy the old key's copies (two custodians).
6. **Compromise rotation**: also treat existing backups encrypted with the
   exposed key as exposed. Re-encrypting old sets does not undo exposure of
   copies already taken. Assess what the attacker could reach, and consider
   rotating the secrets contained in the backups (JWT signing key, integration
   credential encryption key, provider API keys).

## 6. Recovery (key needed for a restore)

1. Read `key_id` from the set's manifest.
2. Obtain the matching key from the secret manager, or from an offline copy if
   that is unavailable (two custodians), onto the restore host only, mode 0400.
3. `BACKUP_KEY_FILE=<path> scripts/restore.sh ...` (§4 of
   `docs/DATABASE_RECOVERY_RUNBOOK.md`). A wrong key stops with
   `wrong key: set was encrypted with key id X` before any data is touched.
4. `shred -u` the key on the restore host when done; log who used it and why.

## 7. Key loss

- **Current key lost, older keys intact**: provision a new key now (§3) and take a
  backup immediately. Sets encrypted with the lost key are unrecoverable; the
  platform has no backups between the last restorable set and the new one.
  Record the gap.
- **All copies of a key lost**: the sets encrypted with it are permanently
  unrecoverable. There is no back door, and none must be added.
- Prevention: the two offline copies (§3.4), plus a yearly **key recovery drill**:
  a custodian retrieves an offline copy, `keyid` matches the recorded id, and
  `restore_drill.sh` succeeds on the newest set using that copy.

## 8. Status of this procedure

| Item | Status |
|---|---|
| Encryption format, wrong-key/tamper rejection | TESTED (`tests/unit/test_backup_crypt.py`) |
| `key_id` in manifests; restore refuses a mismatched key | TESTED (`test_manifest_key_id_selects_the_right_key`) |
| Encrypted backup → restore → app-level read on disposable infrastructure | TESTED (runbook §9) |
| Production key generation on the development host | DONE 2026-12-29 — `/home/ali/.config/aiagent/backup.key`, mode 0600, `key_id` `4070f16c90fc3b49` |
| Secret-manager storage and two separate offline copies | NOT DONE — manual owner/custodian action (no offline media or secret-manager access here) |
| Rotation and recovery drills with the real production key | NOT TESTED — require the offline key copies and a disposable restore target |
| Live `backup.sh` with encryption on the deployed host | DONE 2026-12-29 — verified encrypted sets in `/home/ali/aiagent-backups`, nightly cron and pre-deploy backup; `restore.sh verify` passed (staging DB dropped) and `restore.sh files` passed in a temp dir |
| Old unencrypted dumps in `../backups/` | Retired (shredded) 2026-12-29; unrelated sibling directories preserved |

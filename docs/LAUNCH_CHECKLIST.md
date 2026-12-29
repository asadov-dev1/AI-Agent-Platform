# Launch checklist (public demonstration)

State verified on the development host on **2026-12-29**. Items marked
"Owner action" require your decision, credentials or external access.

## Completed on the development host (2026-12-29)

- Live stack runs the current code with the production overlay
  (`ENVIRONMENT=production`, API bound to `127.0.0.1:8001`, 2 workers, beat,
  PostgreSQL/Redis production settings, `docker-socket-proxy`, `sandbox-worker`).
- Live database is at the single head `d7f9b1c3e5a8`; a super administrator
  exists; the backend passed its health/readiness checks (`/health`, `/ready`).
- `TRUSTED_HOSTS=localhost,127.0.0.1` (hostnames without ports),
  `CORS_ALLOWED_ORIGINS=http://localhost:3001`, `/docs` returns 404 in
  production, `/metrics` requires the bearer token, and `pg_stat_statements`
  is created and queryable.
- Backup key generated outside the repository at
  `/home/ali/.config/aiagent/backup.key` (mode 0600, `key_id`
  `4070f16c90fc3b49`). Encrypted, verified backup sets live in
  `/home/ali/aiagent-backups` (outside the build context, mounted read-only into
  API/worker); nightly user cron at 03:15 and pre-deploy backup are active.
  `restore.sh verify` passed against the live set and `restore.sh files` passed
  into a temp dir. Old unencrypted dumps in `../backups/` were shredded.
- `docker-sandbox` was re-checked read-only: a test container's host-side
  `/proc/<pid>/attr/current` reads `docker-sandbox (enforce)`. C4 full worker
  path evidence remains in `C4_PRODUCTION_READINESS_REPORT.md`.
- Firefox extension CORS is fixed (port-less host permission; 25/25 historical
  verification in `RELEASE_READINESS_REPORT.md`). Android debug APK builds
  locally with JDK 21; GitHub Actions includes Android debug, unsigned
  Windows/macOS desktop and iOS simulator build jobs.
- Release builds verified: backend images from final commit `f5e9151`
  (`.release/images-f5e9151/release.json`, Trivy 0 fixable HIGH/CRITICAL),
  frontend release build from `cba8db5`
  (`.release/frontend-cba8db5/release.json`), Linux desktop `.deb` from
  `cba8db5` (`.release/desktop-cba8db5/ai-agent-platform-desktop_0.1.0_amd64.deb`).
  The repository was pushed to `asadov-dev1/AI-Agent-Platform`; hosted CI is
  active.

## Remaining blockers / owner action required

1. **External credentials:** `BILLING_PROVIDER=disabled` because
   `STRIPE_SECRET_KEY` / `STRIPE_WEBHOOK_SECRET` are not configured (manual
   billing works; hosted checkout cannot be tested). `ALERT_WEBHOOK_URL` /
   `ALERT_WEBHOOK_SECRET` are unset, so alerts only log/store locally.
   `EMBEDDING_API_KEY` is empty (falls back to `OPENROUTER_API_KEY`); no SMTP
   is configured. Keep unsupported features flagged off or supply credentials.
2. **Public HTTPS origin and frontend serving:** the live API is loopback-only
   on this development host and no public TLS reverse proxy or production
   frontend server is deployed. For a public deployment set the public HTTPS
   origin in `.env` (`TRUSTED_HOSTS`, `CORS_ALLOWED_ORIGINS`) and build/serve
   the frontend with `NEXT_PUBLIC_API_URL=https://<api-origin>`.
3. **GitHub repository operations:** the repository is pushed and CI is active;
   configure `production`/`staging` Environments with required reviewers,
   `DEPLOY_ENABLED`, and deploy host/SSH secrets to enable the manual deploy
   job. Do not set live Stripe keys in staging.
4. **Backup key custody:** copy `/home/ali/.config/aiagent/backup.key` into the
   organisation secret manager and two sealed offline copies in separate
   physical locations; record only the `key_id`. Never commit the key.
5. **Signed client distribution:** Android release keystore, Apple
   certificates/profiles/notarisation and Windows code-signing certificate are
   absent. CI artifacts are unsigned/debug/simulator builds, not store-ready
   downloads.

## Deployment steps (for a fresh host, after owner approval)

```
# 1. Validate and deploy with a verified encrypted pre-deploy backup
BACKUP_KEY_FILE=/home/ali/.config/aiagent/backup.key \
BACKUP_DIR=/home/ali/aiagent-backups \
scripts/deploy.sh --env-file .env --environment production --backup

# 2. Confirm state
docker compose --env-file .env -f docker-compose.yml -f docker-compose.prod.yml ps
curl -fsS http://127.0.0.1:8001/health
curl -fsS http://127.0.0.1:8001/ready

# 3. Frontend production build against the public API origin
cd frontend && NEXT_PUBLIC_API_URL=https://<api-origin> npm run build && npx next start -p <free port>
```

The live database is already migrated to `d7f9b1c3e5a8`; the last two
migrations (`c6e8a0b2d4f7`, `d7f9b1c3e5a8`) only create tables
(`llm_providers`, `support_access_grants`, `content_entries`,
`content_revisions`). Downgrade drops those tables.

## After deploying: manual smoke checks (owner sign-off still pending)

- [ ] Sign in as the super admin, change the password, enable MFA (Settings → Security).
- [ ] Super Admin → Models & routing: confirm the effective default model. Optionally restrict the allow-list.
- [ ] Super Admin → Global settings & announcements: set registration mode. Optionally post an
      announcement (audience "both") and confirm it shows on the public site and inside the app.
- [ ] Super Admin → Docs & changelog: publish a changelog entry for the launch and check `/changelog`.
- [ ] Register a normal user from `/register`, send a chat message and check that a real model reply arrives.
- [ ] As super admin, request support access for that user. As the user, approve it in Settings → Support
      access. Confirm that the conversation is readable, then revoke it and confirm access is refused.
- [ ] Open `/demo` signed out (sample data only; no models or tools run).

## Platform availability (as stated on /install)

Web and installable PWA: available. Linux `.deb`, Windows, macOS, Android and
the browser extension: build from source; no signed or store-published build
exists. iOS: Xcode project only, never built on this host (CI simulator job
only). Do not present these as downloadable store apps.

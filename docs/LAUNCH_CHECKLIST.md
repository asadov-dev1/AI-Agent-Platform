# Launch checklist (public demonstration)

State verified on the development host on 2026-12-02. "Owner action" items require your decision or
access, and none of them were done automatically.

## Blockers (owner action required)

1. **The live database is 36 migrations behind.** Live `alembic_version` = `a0b4c3d5e6f7`. Code head =
   `d7f9b1c3e5a8`. The running images predate the Super Admin, public site, marketplace monetization and
   provider-management work. Back up, migrate and redeploy using the steps below.
2. **No super administrator exists yet** (live count 0). Bootstrap one after the migration.
3. **Production configuration is not set in `.env`.** `ENVIRONMENT=development` and `TRUSTED_HOSTS` is unset.
   For a public deployment, set `ENVIRONMENT=production`, `TRUSTED_HOSTS`, `CORS_ALLOWED_ORIGINS` and
   `NEXT_PUBLIC_API_URL` (frontend build) to the public HTTPS origin. See DEPLOYMENT.md §"public URL".
4. **Optional features without credentials:** `EMBEDDING_API_KEY` is unset, so long-term memory and
   knowledge use whatever the embedding config allows. `BILLING_PROVIDER` is unset, so billing runs in test
   mode and no real payments are taken. No SMTP is configured. Decide whether to show these features in the
   demo, or turn them off in Super Admin → Global settings → Feature flags.

Present (values not displayed): `APP_SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `OPENROUTER_API_KEY`,
`GROQ_API_KEY`, `METRICS_TOKEN`, `CORS_ALLOWED_ORIGINS`.

## Deployment steps (run by the owner)

```
# 1. Backup (outside the build context; never overwrite an existing dump)
scripts/backup.sh ../backups
# 2. Build and migrate (36 revisions, a0b4c3d5e6f7 -> d7f9b1c3e5a8)
docker compose build
docker compose run --rm migrate
# 3. Restart only this project's services
docker compose up -d --no-deps api worker beat sandbox-worker
# 4. Bootstrap the super administrator (single use; password from env, change forced on first login)
docker compose exec \
  -e SUPERADMIN_BOOTSTRAP_EMAIL=<owner email> \
  -e SUPERADMIN_BOOTSTRAP_PASSWORD=<initial password, 12+ chars> \
  api python -m app.maintenance.manage_users bootstrap-superadmin
# 5. Frontend production build against the public API origin
cd frontend && NEXT_PUBLIC_API_URL=https://<api-origin> npm run build && npx next start -p <free port>
```

The new migrations `c6e8a0b2d4f7` and `d7f9b1c3e5a8` only create empty tables (`llm_providers`, (`support_access_grants`,
`content_entries`, `content_revisions`). It does not alter existing tables. Downgrade drops those tables.

## After deploying: verify (about 15 minutes)

- [ ] Sign in as the super admin, change the password, enable MFA (Settings → Security).
- [ ] Super Admin → Models & routing: confirm the effective default model. Optionally restrict the allow-list.
- [ ] Super Admin → Global settings & announcements: set registration mode. Optionally post an
      announcement (audience "both") and confirm it shows on the public site and inside the app.
- [ ] Super Admin → Docs & changelog: publish a changelog entry for the launch and check `/changelog`.
- [ ] Register a normal user from `/register`, send a chat message and check that a real model reply arrives.
- [ ] As super admin, request support access for that user. As the user, approve it in Settings → Support
      access. Confirm that the conversation is readable, then revoke it and confirm access is refused.
- [ ] Open `/demo` signed out (sample data only; no models or tools run).
- [ ] Optional: recapture the homepage screenshots against the deployment with
      `frontend/screenshots/app.capture.ts`. Chat and Marketplace screenshots were deliberately not captured
      on the isolated stack, because its model is a test stub and its marketplace holds a test fixture.

## Platform availability (as stated on /install)

Web and installable PWA: available. Windows, Linux (.deb), macOS, Android and the browser extension: build
from source; no signed or store-published build exists. iOS: Xcode project only, never built. Do not
present any of these as downloadable apps.

## Known pre-existing issues (not introduced by this release)

- `frontend` Vitest: 16 failures in `tests/sse_state_machine_component.test.tsx` and
  `tests/settings_a11y.test.tsx` (outdated mocks). The count is identical with this release's changes
  stashed.

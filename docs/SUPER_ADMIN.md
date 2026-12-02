# Super Admin Control Center, public site and demo

## Bootstrap (once)

The super administrator is created by an operator with shell access, never over HTTP:

    docker compose exec \
      -e SUPERADMIN_BOOTSTRAP_EMAIL=<owner email> \
      -e SUPERADMIN_BOOTSTRAP_PASSWORD=<initial password, 12+ chars> \
      api python -m app.maintenance.manage_users bootstrap-superadmin

* The email is the sign-in name. The password exists only in the server environment. It is never
  in source code, migrations, frontend bundles or committed config, and it is stored only as an Argon2id hash.
* The command refuses to run if any super administrator exists, or if the sign-in name is already taken.
  That makes it single-use and stops it from taking over an existing account.
* The account has `must_change_password`. Until the password is changed through
  `POST /api/v1/auth/password` (UI: `/account/password`), the API refuses every call except
  `/auth/me`, `/auth/logout` and `/auth/password`.
* Optional MFA: Settings → Security (existing TOTP flow). Recovery: `manage_users reset-password <name>`.
* Migration `a8c0e2f4b6d8` must be applied first (adds the `superadmin` role, `must_change_password`,
  `deleted_at`, `platform_settings`, `contact_messages`).

## Roles

| Role | Permissions |
|---|---|
| `user` | own data only |
| `admin` | every `admin:*` permission (existing /admin, ops, billing, moderation) |
| `superadmin` | everything above plus `superadmin:access` (`/api/v1/super-admin/*`) |

Ordinary admins cannot change a superadmin account. Nobody can suspend, delete, reset or change the role of
their own account from the console. The last active superadmin cannot be removed.

## API (`/api/v1/super-admin`, rate limited 240/min/user, audited)

`GET dashboard` · `GET users` · `GET users/{id}` · `POST users/{id}/{suspend|reactivate|restore|revoke-sessions|revoke-api-keys|force-password-reset}` ·
`POST users/{id}/delete` (body `confirm_username`; soft, reversible) · `PUT users/{id}/role` · `GET organizations` ·
`GET jobs` · `POST jobs/{id}/{retry|cancel}` · `GET executions` · `GET settings` · `PUT settings/{feature_flags|registration|maintenance|announcement}` ·
`GET audit` (filters: action prefix, actor, resource, outcome, request id, time) · `GET contact-messages` · `POST contact-messages/{id}/status`.

Each mutation writes an `audit_logs` row: `superadmin.*`, actor, target, `before`/`after`, request ID and IP.
The audit log has no update or delete path. Forced resets return a temporary password once. That password is never
stored in plaintext or written to the audit log.

The UI also reuses the existing admin endpoints: quotas, organization suspend/reinstate, ops/alerts, billing
admin, marketplace moderation and provider status.

## Platform settings

Stored in `platform_settings`, the durable source of truth. Each API process caches them for 10 s, so a change
reaches every worker within about 10 s with no restart.

* `maintenance`: middleware answers 503 `maintenance_mode` for all `/api/*` except auth, health, metrics,
  `/api/v1/super-admin`, public config/contact and billing webhooks. It fails open if settings can't be read.
* `registration`: `closed` makes `POST /auth/register` answer 403.
* `feature_flags`: router-level gates answer 403 `feature_disabled` for marketplace, browser, code, research,
  workflows and the public demo.
* `announcement`: banner on the public site.

## Public endpoints

`GET /api/v1/public/config` · `GET /api/v1/public/plans` (active plans, no provider ids) ·
`POST /api/v1/public/contact` (3/min/IP, honeypot) · `GET /api/v1/demo/workspace` · `POST /api/v1/demo/chat` (10/min/IP).

The demo serves fixed in-memory fixtures (`app/demo/fixtures.py`). It does no database reads or writes and makes
no model, tool, sandbox or network calls. Every response carries `simulated: true`.

## Known gaps

* No platform-wide model allow-list or routing-policy editor yet. Providers and models are still configured
  through environment settings; the console shows live status only.
* Execution logs and approval requests are shown as metadata only. There is no cross-user content
  viewer or impersonation ("support access") feature.
* Platform announcements cover the public site. They are not shown inside the authenticated app shell.
* Documentation pages are static content in `frontend/src/lib/marketing/content.ts`, with no CMS.

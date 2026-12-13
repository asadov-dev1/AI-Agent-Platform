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
`GET jobs` · `POST jobs/{id}/{retry|cancel}` · `GET executions` · `GET settings` · `PUT settings/{feature_flags|registration|maintenance|announcement|model_policy}` · `GET models` ·
`GET support-access` · `POST users/{id}/support-access` · `POST support-access/{id}/revoke` · `GET support-access/{id}/conversations[/{conversation_id}]` ·
`GET|POST content` · `PUT|DELETE content/{id}` · `POST content/{id}/{publish|unpublish|restore}` · `GET content/{id}/revisions` ·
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


## Model allow-list and routing (`model_policy`)

Stored in `platform_settings` under the key `model_policy`: `allowed_models` (null = all configured),
`default_model` and `fallback_models` (null = `MODEL_FALLBACKS`, at most 5 models).

* The policy can only narrow the catalog the environment configures (tier models, `OPENROUTER_MODEL`,
  `ALLOWED_MODELS_EXTRA`, Groq ids). An unconfigured model is rejected with 422.
* Saving is rejected if the result would leave no usable default. The policy is checked again whenever it is
  applied: if a stored policy no longer matches a changed environment, it is logged and ignored, never
  partially applied.
* Enforced in `ModelRouter`, which handles manual overrides, tier routing, catalogs and user preferences, and
  in `FallbackLLMClient`. If queued work names a model the policy has since withdrawn, it runs on the default
  model and never on the withdrawn one. User fallback chains are filtered to allowed models.
* API servers pick up a change within 10 s. Workers refresh it before each chat or workflow execution.
* With no policy stored, behaviour is exactly as before.

## Support access (consent-based)

`support_access_grants`: `pending` → `approved` (by the user; `expires_at` = approval + 15–1440 min) |
`denied` | `revoked` (by the user or the requesting super admin). "Expired" is computed at read time.

* The request needs a reason of at least 10 characters. The user is notified and sees the reason in
  Settings → Support access. At most 3 pending requests per user.
* Only the requesting super admin can use an approved grant. Scope: read-only list of conversations and
  their messages (id, role, content, status, time). No password hash, MFA secret, API key, provider or
  integration credential, and no file download is reachable through a grant.
* Audit entries: `superadmin.support_access.request|revoke|view` (each list or thread view, including denied
  attempts) and `support_access.approve|deny|revoke`.
* Only an interactive session of the account owner can decide; API keys are refused.

## Documentation and changelog

`content_entries` holds the current draft and the pinned `published_version`. `content_revisions` is
append-only: one row per save. Saving uses optimistic concurrency (`expected_version`; 409 on conflict).
Publishing pins a chosen revision. Restoring copies an old revision forward as a new version. The public API
`GET /api/v1/public/content/{docs|changelog}[/{slug}]` serves only the published revision. Markdown is
rendered by the frontend's React renderer; raw HTML is never injected. Published docs appear on `/docs`
next to the built-in guides, and changelog entries appear at the top of `/changelog`. Every change is
audited as `superadmin.content.*`.

## Announcements

The `announcement` setting has `audience`: `public`, `app` or `both`. The signed-in app shows it above every
page. Info and warning messages can be dismissed per device; critical messages and maintenance notices
cannot.

## AI providers (no env or code change)

Super Admin → AI providers → **Add provider**: id, display name, https endpoint (base URL or full
`/chat/completions` URL), API key and model ids. **Fetch model list** calls the provider's `/models`
endpoint. Models are addressed as `p/<id>/<model>` and appear in every model picker within ~10 s.

* Any API that speaks the OpenAI chat-completions format. Providers with a different wire format (native
  Anthropic Messages, Gemini) need a gateway that speaks it.
* Key: Fernet-encrypted at rest (HKDF from `APP_SECRET_KEY`, purpose `llm-provider-key`), held decrypted
  only in process memory, never returned (4-character hint) and never written to the audit log.
* Endpoint: https, port 443, no credentials, query or fragment, and every resolved address must be public
  (no internal network or cloud metadata). Checked on save and on test; a DNS change after that is not
  re-checked on every call.
* Each provider has its own circuit breaker (`p:<id>`) and appears in the provider health overview.
  Disable or delete takes effect within ~10 s. The `model_policy` allow-list still applies on top.
* Migration `d7f9b1c3e5a8` (one new table, `llm_providers`).

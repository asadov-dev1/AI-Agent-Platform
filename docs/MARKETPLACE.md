# Marketplace & integrations (Phase 12)

Generic listing layer on top of the existing custom-agent marketplace
(`/api/v1/marketplace/agents`, unchanged). Kinds: `agent`, `tool`,
`workflow_template`, `integration`.

## Lifecycle
Publisher registers (`POST /api/v1/publisher`) -> creates a listing
(draft) -> adds a version (draft, validated) -> submits it (`in_review`,
immutable, content-hashed) -> a moderator approves (`approved`, becomes the
live version) or rejects. Later: new versions, `rollback` to an earlier
approved version, `yank` a bad one (installs on it are suspended until they
update). Moderators can suspend/restore/remove listings and suspend or
verify publishers; every action is in `marketplace_moderation_events`
(visible to the publisher) and `audit_logs`.

## Security model
* Capabilities are declared by the publisher and **derived** by the
  platform from the content; any mismatch is rejected
  (`app/marketplace/manifest.py`). Installers must accept exactly the
  declared set; widening on update needs fresh consent.
* Package content is data. Agents become a private `CustomAgent` for the
  installer (same tool allow-list/approval rules), workflow templates a
  normal workflow, integrations a connector driven by the platform's own
  SSRF-hardened HTTP client. Tool packages are `runtime: sandbox` only and
  are never executed in the API process.
* An integration manifest may declare `idempotency_header` (a header name the
  service deduplicates writes by, e.g. `Idempotency-Key`; reserved headers and
  the auth header are refused). Agent writes (POST/PUT/PATCH/DELETE) made inside
  a goal run or chat execution then carry a stable per-operation key in it, and
  an interrupted write is re-sent with the same key. Without it, such a write is
  held as `uncertain` instead of being repeated (docs/PLATFORM_FEATURES.md,
  "Durable tool-level idempotency"). Omitted, content normalises as before.
* `request_id_header` (optional): a header the service records a request id
  from WITHOUT promising to deduplicate by it. Writes carry the operation key in
  it; an interrupted write is still held `uncertain` (re-sending is not safe).
* `operation_lookup_path` (optional, e.g. `/requests/{key}`; `{key}` exactly
  once, needs `idempotency_header` or `request_id_header`): a GET the platform
  uses to reconcile an uncertain write. 2xx means the request was applied, 404
  must mean the service NEVER applied it, anything else is treated as unknown.
  The platform trusts this contract as declared; it cannot verify it.
* Integration credentials are Fernet-encrypted (`MARKETPLACE_ENCRYPTION_KEY`,
  or HKDF-derived from `APP_SECRET_KEY`), write-only, bound to one install,
  invisible to publishers; install `config` rejects secret-shaped keys.
* Publisher, admin and credential endpoints are outside the API-key
  surface; only discovery/install use the existing `agents` scope.
* Paid listings carry price metadata only; installing one returns 402.

## Tool packages and health sweeps
* `POST /api/v1/marketplace/installs/{id}/invoke` (`{project_id, input}`)
  validates the input against the package `input_schema`, checks the
  install is enabled and holds `sandbox:execute`, requires a project the
  caller can access, and queues an ordinary sandbox run (offline,
  confined, platform timeout of 30 s, max 3 active runs per user). The
  tool reads `TOOL_INPUT_FILE` (also `argv[1]`) and prints its result;
  poll `GET /api/v1/sandbox/{sandbox_id}`. Runs are recorded as
  `tool_run` usage events.
* Celery beat task `check-integration-health` probes enabled integration
  installs not checked within `INTEGRATION_HEALTH_INTERVAL_SECONDS`
  (default 900), one transaction per install; missing credentials are
  recorded as unhealthy.

## Paid listings
Paid and subscription listings use the billing provider checkout
(`docs/BILLING.md`). A verified webhook records the purchase, grants the
entitlement, and the listing can then be installed; receipts are available
to the buyer. Revenue is attributed to the publisher through
`marketplace_revenue_entries` (gross/fee/net); refunds reverse the entries.
There is no payout code and no `paid` payout state.

## Known limits
* Marketplace tools are invoked explicitly by the user/API; they are not
  yet offered to agents as callable tools.
* Result retrieval for tool runs reuses the sandbox endpoints (no
  tool-specific result schema).
* Payouts to publishers are not implemented; revenue entries are
  accounting/attribution records only.

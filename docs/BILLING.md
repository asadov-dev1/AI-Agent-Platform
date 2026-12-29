# Billing, subscriptions and monetization (Phase 14)

## Model
* **Plans** (`billing_plans`, seeded Free/Pro/Team/Enterprise): price per interval (per seat for organization plans), `limits`, `features`, provider price ids. Editable by admins (`PATCH /api/v1/admin/billing/plans/{id}`). Seeded prices/limits are starting values, not commercial decisions.
* **Accounts** (`billing_accounts`): one per user or organization; organization accounts have a `billing_owner_user_id`.
* **Subscriptions**: local mirror of the provider's state, one live per account (DB-enforced). `provider='manual'` = admin-assigned (Enterprise/comps), invoiced offline.
* **Limit precedence everywhere:** admin override > plan limit > platform default. Free has no limits, so Free users behave exactly as before billing. An organization with no subscription is "unbilled": no plan limits, no seat cap.
* Past-due keeps the plan for `BILLING_PAST_DUE_GRACE_DAYS`, then falls back to Free.

## Usage metering (no duplicate accounting)
Tokens/cost -> `usage_records`; agent runs -> `executions`; sandbox seconds -> `sandboxes`; storage -> `project_files`; API requests -> `usage_meter_events` (idempotent ledger, hourly accumulating rows per API key). Usage is always measured server-side. Enforced: tokens/cost/daily messages/agent runs (chat gate), sandbox time (sandbox + code-exec submit), storage (upload), API requests (API-key auth), seats (invite/accept). Enforcement is a pre-work gate, so in-flight work may finish past a limit.

## Payments
`app/billing/`: `PaymentProvider` interface; `StripeProvider` (REST via httpx, idempotency keys, retries); `TestProvider` (no network/money; checkout is completed by signed events delivered through the real webhook pipeline). `BILLING_PROVIDER=disabled|test|stripe`. `test` is refused in production; `sk_live_` keys are refused unless `BILLING_ALLOW_LIVE=true`. Secrets are environment-only and never stored or logged.

Webhook (`POST /api/v1/billing/webhooks/{provider}`): HMAC signature over the raw body with timestamp tolerance -> stored in `billing_events` under UNIQUE(provider, event id) -> processed in a savepoint -> on failure retried with backoff (`retry_billing_events` beat task) up to `BILLING_WEBHOOK_MAX_ATTEMPTS`, then parked `dead` (admin can requeue). Contradictory data (unknown checkout session, amount mismatch, foreign customer) is parked immediately. Older events than the newest applied are ignored.

Lifecycle: checkout (our own `billing_checkouts` row is required to honor a confirmation) -> upgrade immediate (prorated) / downgrade scheduled for period end -> cancel at period end or now -> resume. `billing_maintenance` applies due downgrades and reconciles subscriptions that missed a renewal event.

## Marketplace
Paid listings: purchase checkout -> verified webhook completes `marketplace_purchases` (amount must equal the snapshotted price) -> install allowed. `marketplace_revenue_entries` attributes gross/fee/net (`MARKETPLACE_PLATFORM_FEE_BPS`); refunds reverse them. **There is no payout code and no 'paid' state**; payouts remain disabled.

## Admin
`/api/v1/admin/billing/*` (permissions `admin:billing:read|write`): plans, accounts, manual grants, cancel, reconcile, refunds (required `Idempotency-Key`; pending row committed before money moves), manual credits/adjustments (`POST /accounts/{id}/adjustments`, kind `credit|adjustment`, required `Idempotency-Key`; completed ledger entries attributed to the admin and audited as `billing.credit_recorded` / `billing.adjustment_recorded`; an identical retry returns the original entry and a reused key with different parameters is refused), webhook events/requeue, billing audit (`billing.*` actions). Org billing is under `/api/v1/organizations/{id}/billing` (`org:billing:read|manage`, or the designated billing owner). API keys cannot reach any billing endpoint.

## Limitations
* Live Stripe was not exercised (no credentials); Stripe wire handling is covered by mocked-transport and fixture tests only. Stripe Tax, dunning emails, hosted-invoice PDF generation and overage (pay-as-you-go) charging are not implemented; plans use hard caps.
* Manual credits/adjustments are ledger records only (accounting and audit): they do not create a spendable wallet balance, change subscription entitlements, or automatically offset future invoices.
* Org usage `agent_runs`/sandbox/storage/API caps are reported on the dashboard; the org chat gate enforces tokens, cost and messages.
* Per-API-request cost: one plan lookup + one upsert (+ a sum when the plan caps requests).

'use client';

import { MarketplaceCommission } from '@/components/platform/marketplace-commerce';
import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  adminAccounts, adminBillingAudit, adminCancel, adminEvents, adminPayments, adminPlans, adminReconcile,
  adminRefund, adminRequeue, adminUpdatePlan, type AdminAccount, type Plan,
} from '@/lib/api/billing';
import { LIMIT_LABELS, money } from '@/lib/billing-format';
import { useAction, useLoader } from '@/lib/use-loader';

function PlanEditor({ plan, onSaved }: { plan: Plan; onSaved: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [month, setMonth] = useState(String(plan.price_cents_month));
  const [year, setYear] = useState(String(plan.price_cents_year));
  const [limits, setLimits] = useState<Record<string, string>>(
    Object.fromEntries(Object.keys(LIMIT_LABELS).map((k) => [k, plan.limits[k] === undefined ? '' : String(plan.limits[k])])));
  const [priceIds, setPriceIds] = useState({ month: plan.provider_price_ids?.month ?? '', year: plan.provider_price_ids?.year ?? '' });
  const { busy, act } = useAction(setError);
  const save = async () => {
    setError(null);
    const lim = Object.fromEntries(Object.entries(limits).filter(([, v]) => v.trim() !== '').map(([k, v]) => [k, Number(v)]));
    const ids = Object.fromEntries(Object.entries(priceIds).filter(([, v]) => v.trim() !== ''));
    if (await act(() => adminUpdatePlan(r, plan.id, { price_cents_month: Number(month), price_cents_year: Number(year), limits: lim, provider_price_ids: ids }))) onSaved();
  };
  return (
    <Card title={`${plan.name} (${plan.key})`} actions={plan.is_active === false ? <Badge value="expired" /> : undefined}>
      <ErrorNote message={error} />
      <div className="panel-row">
        <label className="panel-stack"><span className="auth-label">Price / month (cents)</span>
          <input className="field-control" style={{ width: '9rem' }} inputMode="numeric" disabled={plan.key === 'free'} value={month} onChange={(e) => setMonth(e.target.value)} /></label>
        <label className="panel-stack"><span className="auth-label">Price / year (cents)</span>
          <input className="field-control" style={{ width: '9rem' }} inputMode="numeric" disabled={plan.key === 'free'} value={year} onChange={(e) => setYear(e.target.value)} /></label>
        {(['month', 'year'] as const).map((i) => (
          <label key={i} className="panel-stack"><span className="auth-label">Provider price id ({i})</span>
            <input className="field-control" style={{ width: '12rem' }} value={priceIds[i]} onChange={(e) => setPriceIds({ ...priceIds, [i]: e.target.value })} /></label>
        ))}
      </div>
      <div className="panel-row">
        {Object.entries(LIMIT_LABELS).map(([k, label]) => (
          <label key={k} className="panel-stack"><span className="auth-label">{label}</span>
            <input className="field-control" style={{ width: '10rem' }} inputMode="decimal" placeholder="Inherit default" value={limits[k]} onChange={(e) => setLimits({ ...limits, [k]: e.target.value })} /></label>
        ))}
      </div>
      <p className="panel-muted">Empty = inherit the platform default; 0 = unlimited.</p>
      <button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => void save()}>Save plan</button>
    </Card>
  );
}

function AccountRow({ account, onChanged }: { account: AdminAccount; onChanged: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const payments = useLoader((req) => (open ? adminPayments(req, account.id) : Promise.resolve([])), [open, account.id]);
  const { busy, act } = useAction(setError);
  const refund = async (id: number, amount: number) => {
    const reason = window.prompt(`Reason for refunding ${money(amount)}?`);
    if (!reason || reason.trim().length < 3) return;
    if (await act(() => adminRefund(r, id, { amount_cents: amount, reason: reason.trim() }, crypto.randomUUID()))) { await payments.reload(); onChanged(); }
  };
  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      <div className="panel-row">
        <strong>{account.organization_id ? `Org #${account.organization_id}` : `User #${account.user_id}`}</strong>
        <span>{account.plan_key ?? 'free'}</span>{account.status ? <Badge value={account.status} /> : null}
        <span className="panel-muted">{account.provider ?? '—'}{account.seats ? ` · ${account.seats} seats` : ''}{account.current_period_end ? ` · until ${formatDate(account.current_period_end)}` : ''}</span>
        <button type="button" className="button-secondary panel-button-sm" onClick={() => setOpen(!open)} aria-expanded={open}>Payments</button>
        <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void act(() => adminReconcile(r, account.id)).then(onChanged)}>Reconcile</button>
        {account.status && ['active', 'trialing', 'past_due'].includes(account.status) ? (
          <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => {
            const reason = window.prompt('Reason for canceling this subscription now?');
            if (reason && reason.trim().length >= 3) void act(() => adminCancel(r, account.id, reason.trim(), true)).then(onChanged);
          }}>Cancel now</button>
        ) : null}
      </div>
      {open ? (payments.data ?? []).map((p) => (
        <div key={p.id} className="panel-row">
          <span>{formatDate(p.created_at)}</span><span>{money(p.amount_cents, p.currency)}</span><Badge value={p.status} />
          {p.amount_refunded_cents ? <span className="panel-muted">refunded {money(p.amount_refunded_cents, p.currency)}</span> : null}
          {['succeeded', 'partially_refunded'].includes(p.status) && p.amount_cents > p.amount_refunded_cents ? (
            <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void refund(p.id, p.amount_cents - p.amount_refunded_cents)}>
              Refund remaining {money(p.amount_cents - p.amount_refunded_cents, p.currency)}
            </button>
          ) : null}
        </div>
      )) : null}
    </div>
  );
}

/** Administrator billing controls: plan configuration, accounts, refunds, webhook events and audit history. */
export function AdminBilling(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const plans = useLoader((req) => adminPlans(req));
  const accounts = useLoader((req) => adminAccounts(req));
  const events = useLoader((req) => adminEvents(req));
  const audit = useLoader((req) => adminBillingAudit(req));
  const { busy, act } = useAction(setError);
  const problems = (events.data ?? []).filter((e) => ['failed', 'dead'].includes(e.status));
  return (
    <div className="panel-stack">
      <h2 className="panel-card-title">Billing</h2>
      <ErrorNote message={error ?? plans.error ?? accounts.error} />
      {plans.loading && !plans.data ? <Loading /> : null}
      {(plans.data ?? []).map((p) => <PlanEditor key={`${p.id}-${p.price_cents_month}`} plan={p} onSaved={() => { void plans.reload(); void audit.reload(); }} />)}
      <MarketplaceCommission />
      <Card title="Billing accounts">
        {accounts.data && accounts.data.length === 0 ? <Empty>No billing accounts yet.</Empty> : null}
        {(accounts.data ?? []).map((a) => <AccountRow key={a.id} account={a} onChanged={() => { void accounts.reload(); void audit.reload(); }} />)}
      </Card>
      <Card title="Webhook events needing attention">
        {problems.length === 0 ? <Empty>No failed or parked events.</Empty> : null}
        {problems.map((e) => (
          <div key={e.id} className="panel-row">
            <code className="panel-mono">{e.event_type}</code><Badge value={e.status} /><span className="panel-muted">attempts {e.attempts} · {e.last_error ?? ''}</span>
            <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => adminRequeue(r, e.id)).then(() => events.reload())}>Retry</button>
          </div>
        ))}
      </Card>
      <Card title="Billing audit history">
        {(audit.data ?? []).map((a) => (
          <div key={a.id} className="panel-row"><code className="panel-mono">{a.action}</code><Badge value={a.outcome} /><span className="panel-muted">user {a.actor_user_id ?? '—'} · {formatDate(a.created_at)}</span></div>
        ))}
      </Card>
    </div>
  );
}

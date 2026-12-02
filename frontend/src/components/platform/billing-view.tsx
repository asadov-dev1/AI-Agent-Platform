'use client';

import { MarketplaceBuyerHistory } from '@/components/platform/marketplace-commerce';
import { useState, type ReactElement } from 'react';

import { BillingHistory } from '@/components/platform/billing-history';
import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  cancelSubscription, changePlan, getBilling, listPlans, openPortal, resumeSubscription, startCheckout,
  type BillingOverview, type Interval, type MeterLine, type Plan,
} from '@/lib/api/billing';
import { FEATURE_LABELS, formatMeter, hasCap, LIMIT_LABELS, planPrice } from '@/lib/billing-format';
import { useAction, useLoader } from '@/lib/use-loader';

function UsageRow({ line }: { line: MeterLine }): ReactElement {
  const capped = hasCap(line);
  const pct = capped ? Math.min(100, (Number(line.used) / Number(line.limit)) * 100) : 0;
  const window = line.window === 'month' ? 'this month' : line.window === 'day' ? 'today' : 'now';
  return (
    <div className="panel-stack">
      <div className="panel-row">
        <strong>{line.label}</strong>
        <span className="panel-muted">
          {formatMeter(line, line.used)} {capped ? `of ${formatMeter(line, line.limit as string)}` : '(no cap)'} {window}
        </span>
        {line.exceeded ? <Badge value="denied" /> : null}
      </div>
      {capped ? <progress aria-label={`${line.label} used`} value={pct} max={100} style={{ width: '100%' }} /> : null}
    </div>
  );
}

function PlanCard({ plan, overview, orgId, canManage, onChanged }: {
  plan: Plan; overview: BillingOverview; orgId?: number; canManage: boolean; onChanged: () => Promise<void>;
}): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [interval, setInterval] = useState<Interval>(overview.subscription?.interval ?? 'month');
  const [seats, setSeats] = useState(String(overview.subscription?.seats ?? plan.min_seats));
  const { busy, act } = useAction(setError);
  const sub = overview.subscription;
  const current = overview.plan?.key === plan.key && overview.source === 'subscription';
  const body = { plan_key: plan.key, interval, ...(plan.scope === 'organization' ? { seats: Number(seats) } : {}) };
  const live = sub && ['active', 'trialing'].includes(sub.status);

  const choose = async () => {
    setError(null);
    if (live) {
      if (await act(() => changePlan(r, body, orgId))) await onChanged();
    } else {
      await act(async () => { window.location.assign((await startCheckout(r, body, orgId)).url); });
    }
  };

  return (
    <Card title={plan.name} actions={current ? <Badge value="current" /> : undefined}>
      <ErrorNote message={error} />
      <p className="panel-muted">{plan.description}</p>
      <p><strong>{planPrice(plan, interval)}</strong></p>
      <ul>
        {Object.entries(plan.limits).map(([k, v]) => (
          <li key={k}>{LIMIT_LABELS[k] ?? k}: {Number(v) === 0 ? 'Unlimited' : Number(v).toLocaleString('en-US')}</li>
        ))}
        {Object.entries(plan.features).filter(([, on]) => on).map(([k]) => <li key={k}>{FEATURE_LABELS[k] ?? k}</li>)}
      </ul>
      {plan.self_serve ? (
        <div className="panel-row">
          <label className="auth-label" htmlFor={`interval-${plan.key}`}>Billing</label>
          <select id={`interval-${plan.key}`} className="field-control" style={{ width: '8rem' }} value={interval} onChange={(e) => setInterval(e.target.value as Interval)}>
            <option value="month">Monthly</option>
            <option value="year">Yearly</option>
          </select>
          {plan.scope === 'organization' ? (
            <>
              <label className="auth-label" htmlFor={`seats-${plan.key}`}>Seats</label>
              <input id={`seats-${plan.key}`} className="field-control" style={{ width: '6rem' }} type="number" min={plan.min_seats} max={plan.max_seats ?? undefined} value={seats} onChange={(e) => setSeats(e.target.value)} />
            </>
          ) : null}
          <button type="button" className="button-primary panel-button-sm"
            disabled={busy || !canManage || !plan.purchasable}
            onClick={() => void choose()}>
            {current ? 'Update subscription' : live ? 'Switch to this plan' : 'Subscribe'}
          </button>
        </div>
      ) : (
        <p className="panel-muted">{plan.key === 'free' ? 'Included for everyone.' : 'Arranged with the platform team — contact your administrator or sales.'}</p>
      )}
      {plan.self_serve && !plan.purchasable ? <p className="panel-muted">Not available for purchase on this deployment.</p> : null}
    </Card>
  );
}

/** Subscription, usage and history for one billing owner (the caller, or an organization). */
export function BillingView({ orgId, canManage }: { orgId?: number; canManage: boolean }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const overview = useLoader((req) => getBilling(req, orgId), [orgId]);
  const plans = useLoader((req) => listPlans(req));
  const { busy, act } = useAction(setError);
  const o = overview.data;
  const sub = o?.subscription ?? null;
  const scope = orgId ? 'organization' : 'individual';
  const visiblePlans = (plans.data ?? []).filter((p) => p.scope === scope || p.key === 'free');
  const live = !!sub && ['active', 'trialing', 'past_due'].includes(sub.status);

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? overview.error ?? plans.error} />
      {overview.loading && !o ? <Loading /> : null}
      {o ? (
        <>
          {o.provider === 'disabled' ? <p role="status" className="panel-muted">Online payments are not enabled on this deployment. Your plan and usage are shown below.</p> : null}
          {o.provider === 'test' ? <p role="status" className="panel-muted">Test mode: no real money moves.</p> : null}
          <Card title="Current plan" actions={sub ? <Badge value={sub.status} /> : undefined}>
            <p>
              <strong>{o.plan?.name ?? 'No plan'}</strong>
              {o.source === 'unbilled' ? ' — this organization has no subscription and is not limited by a plan.' : null}
              {o.source === 'free' ? ' — the default plan.' : null}
            </p>
            {sub ? (
              <p className="panel-muted">
                {sub.interval === 'year' ? 'Yearly' : 'Monthly'}{orgId ? ` · ${sub.seats} seats${o.seats_in_use !== null ? ` (${o.seats_in_use} in use)` : ''}` : ''}
                {sub.current_period_end ? ` · ${sub.cancel_at_period_end ? 'ends' : 'renews'} ${formatDate(sub.current_period_end)}` : ''}
              </p>
            ) : null}
            {sub?.cancel_at_period_end ? <p role="status">Scheduled to cancel at the end of the period; you keep access until then.</p> : null}
            {sub?.pending_plan_key || sub?.pending_seats ? (
              <p role="status">A change is scheduled for the end of the period{sub.pending_plan_key ? `: ${sub.pending_plan_key}` : ''}{sub.pending_seats ? ` · ${sub.pending_seats} seats` : ''}.</p>
            ) : null}
            {sub?.status === 'past_due' ? <p role="alert">The last payment failed. Update your payment method to keep your plan.</p> : null}
            {live && canManage && sub?.provider !== 'manual' ? (
              <div className="panel-row">
                <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                  onClick={() => void act(async () => { window.location.assign((await openPortal(r, orgId)).url); })}>Manage payment method</button>
                {sub?.cancel_at_period_end ? (
                  <button type="button" className="button-primary panel-button-sm" disabled={busy}
                    onClick={() => void act(() => resumeSubscription(r, orgId)).then(() => overview.reload())}>Resume subscription</button>
                ) : (
                  <button type="button" className="button-quiet panel-button-sm" disabled={busy}
                    onClick={() => { if (window.confirm('Cancel at the end of the current period?')) void act(() => cancelSubscription(r, false, orgId)).then(() => overview.reload()); }}>Cancel at period end</button>
                )}
              </div>
            ) : null}
            {sub?.provider === 'manual' ? <p className="panel-muted">This plan is managed by the platform team.</p> : null}
            {!canManage ? <p className="panel-muted">Only a billing manager can change the subscription.</p> : null}
          </Card>

          <Card title="Usage">
            {o.usage.map((line) => <UsageRow key={line.meter} line={line} />)}
          </Card>

          <h2 className="panel-card-title">Plans</h2>
          {plans.loading && !plans.data ? <Loading /> : null}
          {plans.data && visiblePlans.length === 0 ? <Empty>No plans are available.</Empty> : null}
          <div className="panel-grid">
            {visiblePlans.map((p) => (
              <PlanCard key={`${p.key}-${sub?.id ?? 0}-${sub?.plan_key ?? ''}`} plan={p} overview={o} orgId={orgId} canManage={canManage} onChanged={overview.reload} />
            ))}
          </div>
          {!orgId ? <MarketplaceBuyerHistory /> : null}
          <BillingHistory orgId={orgId} />
        </>
      ) : null}
    </div>
  );
}

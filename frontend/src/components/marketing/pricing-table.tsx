'use client';

import Link from 'next/link';
import { useEffect, useState, type ReactElement } from 'react';

import { getPublicPlans, type PublicPlan } from '@/lib/api/public';

const money = (cents: number, currency: string) =>
  new Intl.NumberFormat('en-US', { style: 'currency', currency, maximumFractionDigits: cents % 100 ? 2 : 0 }).format(cents / 100);

const label = (key: string) => key.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());

export function PricingTable(): ReactElement {
  const [plans, setPlans] = useState<PublicPlan[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [yearly, setYearly] = useState(false);
  useEffect(() => { void getPublicPlans().then(setPlans).catch(() => setError('Plans could not be loaded right now. Please try again later.')); }, []);

  if (error) return <p className="mk-alert" role="alert">{error}</p>;
  if (!plans) return <p className="mk-muted" role="status">Loading plans…</p>;
  if (plans.length === 0) return <p className="mk-muted">No public plans are configured on this deployment yet. <Link href="/contact?kind=sales">Contact us</Link> for access.</p>;

  return (
    <>
      <div className="mk-toggle" role="group" aria-label="Billing period">
        <button type="button" aria-pressed={!yearly} onClick={() => setYearly(false)}>Monthly</button>
        <button type="button" aria-pressed={yearly} onClick={() => setYearly(true)}>Yearly</button>
      </div>
      <div className="mk-grid mk-grid-3">
        {plans.map((plan) => {
          const cents = yearly ? plan.price_cents_year : plan.price_cents_month;
          return (
            <article key={plan.key} className="mk-card mk-plan">
              <h2 className="mk-h3">{plan.name}</h2>
              <p className="mk-muted">{plan.description}</p>
              <p className="mk-price">{cents === 0 ? 'Free' : money(cents, plan.currency)}{cents ? <span>/{yearly ? 'year' : 'month'}{plan.scope === 'organization' ? ' per seat' : ''}</span> : null}</p>
              {plan.trial_days ? <p className="mk-small">{plan.trial_days}-day trial</p> : null}
              <ul className="mk-list">
                {Object.entries(plan.limits).map(([k, v]) => <li key={k}>{label(k)}: {v === null || v === 0 ? 'Unlimited' : String(v)}</li>)}
                {Object.entries(plan.features).filter(([, v]) => v === true).map(([k]) => <li key={k}>{label(k)}</li>)}
              </ul>
              {plan.self_serve
                ? <Link className="mk-btn mk-btn-primary" href="/register">{plan.purchasable ? 'Get started' : 'Create account'}</Link>
                : <Link className="mk-btn mk-btn-ghost" href="/contact?kind=sales">Contact sales</Link>}
            </article>
          );
        })}
      </div>
      <p className="mk-small mk-muted">Subscriptions are managed in Billing after sign-in. Taxes may apply.</p>
    </>
  );
}

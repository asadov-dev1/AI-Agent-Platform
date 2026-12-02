'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  adminCommission, cancelMarketplaceSubscription, downloadPurchaseReceipt, getPublisherRevenue, getPublisherSales,
  getPublisherSubscribers, listMarketplacePurchases, listMarketplaceSubscriptions, resumeMarketplaceSubscription,
} from '@/lib/api/billing';
import { updateListing, type OwnListing, type PricingModel } from '@/lib/api/marketplace';
import { money } from '@/lib/billing-format';
import { useAction, useLoader } from '@/lib/use-loader';

const CURRENCIES = ['USD', 'EUR', 'GBP', 'CAD', 'AUD', 'NZD', 'CHF', 'SEK', 'NOK', 'DKK', 'SGD'];

/** Buyer: marketplace subscriptions (cancel / resume) and one-time purchases with receipts. */
export function MarketplaceBuyerHistory(): ReactElement {
  const { requestAuthenticated, getAccessToken } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const subs = useLoader((r) => listMarketplaceSubscriptions(r));
  const purchases = useLoader((r) => listMarketplacePurchases(r));
  const { busy, act } = useAction(setError);
  return (
    <>
      <ErrorNote message={error ?? subs.error ?? purchases.error} />
      <Card title="Marketplace subscriptions">
        {subs.loading && !subs.data ? <Loading /> : null}
        {subs.data && subs.data.length === 0 ? <Empty>No marketplace subscriptions.</Empty> : null}
        {(subs.data ?? []).map((s) => {
          const live = ['trialing', 'active', 'past_due', 'unpaid'].includes(s.status);
          return (
            <div key={s.id} className="panel-row">
              <strong>{s.listing_name}</strong>
              <Badge value={s.status} />
              <span>{money(s.amount_cents, s.currency)}/{s.interval}</span>
              <span className="panel-muted">
                {s.trial_end && s.status === 'trialing' ? `trial ends ${formatDate(s.trial_end)} · ` : ''}
                {s.cancel_at_period_end ? 'ends' : 'renews'} {formatDate(s.current_period_end)}
              </span>
              {live && !s.cancel_at_period_end ? (
                <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                  onClick={() => { void act(async () => { await cancelMarketplaceSubscription(requestAuthenticated, s.id, false); await subs.reload(); }); }}>
                  Cancel at period end
                </button>
              ) : null}
              {live && s.cancel_at_period_end ? (
                <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                  onClick={() => { void act(async () => { await resumeMarketplaceSubscription(requestAuthenticated, s.id); await subs.reload(); }); }}>
                  Resume
                </button>
              ) : null}
              {live ? (
                <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                  onClick={() => {
                    if (!window.confirm(`End ${s.listing_name} now? Access stops immediately.`)) return;
                    void act(async () => { await cancelMarketplaceSubscription(requestAuthenticated, s.id, true); await subs.reload(); });
                  }}>
                  End now
                </button>
              ) : null}
            </div>
          );
        })}
        <p className="panel-muted">Subscription invoices appear under Invoices below.</p>
      </Card>
      <Card title="Marketplace purchases">
        {purchases.loading && !purchases.data ? <Loading /> : null}
        {purchases.data && purchases.data.length === 0 ? <Empty>No marketplace purchases.</Empty> : null}
        {(purchases.data ?? []).map((p) => (
          <div key={p.id} className="panel-row">
            <strong>{p.listing_name}</strong>
            <Badge value={p.status} />
            <span>{money(p.amount_cents, p.currency)}</span>
            {p.amount_refunded_cents > 0 ? <span className="panel-muted">refunded {money(p.amount_refunded_cents, p.currency)}</span> : null}
            <span className="panel-muted">{formatDate(p.completed_at ?? p.created_at)}</span>
            <button type="button" className="button-secondary panel-button-sm" disabled={busy}
              onClick={() => { void act(async () => { await downloadPurchaseReceipt(getAccessToken(), p.id); }); }}>
              Receipt
            </button>
          </div>
        ))}
      </Card>
    </>
  );
}

/** Publisher: earnings per currency, sales history and subscribers (no buyer identity). */
export function PublisherEarnings(): ReactElement {
  const revenue = useLoader((r) => getPublisherRevenue(r));
  const sales = useLoader((r) => getPublisherSales(r));
  const subs = useLoader((r) => getPublisherSubscribers(r));
  return (
    <>
      <ErrorNote message={revenue.error ?? sales.error ?? subs.error} />
      <Card title="Earnings">
        {revenue.data && revenue.data.length === 0 ? <Empty>No sales yet.</Empty> : null}
        {(revenue.data ?? []).map((r) => (
          <div key={r.currency} className="panel-row">
            <strong>{r.currency}</strong>
            <span>gross {money(r.gross_cents, r.currency)}</span>
            <span>platform commission {money(r.fee_cents, r.currency)}</span>
            <span><b>net {money(r.net_accrued_cents, r.currency)}</b></span>
            {r.reversed_cents > 0 ? <span className="panel-muted">reversed {money(r.reversed_cents, r.currency)}</span> : null}
          </div>
        ))}
        <p className="panel-muted">Earnings are attributed, not paid out: payouts are not enabled on this platform yet.</p>
      </Card>
      <Card title="Subscribers">
        {subs.data && subs.data.by_listing.length === 0 ? <Empty>No subscribers yet.</Empty> : null}
        {(subs.data?.by_listing ?? []).map((l) => (
          <div key={l.listing_id} className="panel-row">
            <strong>{l.listing_name}</strong>
            <span>{l.active} active</span><span>{l.trialing} trialing</span><span>{l.past_due} past due</span>
            <span className="panel-muted">{l.ended} ended</span>
          </div>
        ))}
      </Card>
      <Card title="Sales history">
        {sales.loading && !sales.data ? <Loading /> : null}
        {sales.data && sales.data.length === 0 ? <Empty>No sales yet.</Empty> : null}
        {(sales.data ?? []).map((s) => (
          <div key={s.id} className="panel-row">
            <strong>{s.listing_name}</strong>
            <Badge value={s.kind} /><Badge value={s.status} />
            <span>{money(s.gross_cents, s.currency)}</span>
            <span className="panel-muted">fee {money(s.fee_cents, s.currency)} ({s.fee_bps / 100}%) · net {money(s.net_cents, s.currency)}</span>
            <span className="panel-muted">{formatDate(s.created_at)}</span>
          </div>
        ))}
      </Card>
    </>
  );
}

/** Publisher pricing for one listing. Existing buyers keep the terms they paid for. */
export function ListingPricing({ listing, onSaved }: { listing: OwnListing; onSaved: () => void }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [model, setModel] = useState<PricingModel>(listing.pricing_model);
  const [amount, setAmount] = useState((listing.price_cents / 100).toFixed(2));
  const [currency, setCurrency] = useState(listing.currency);
  const [interval, setInterval] = useState<'month' | 'year'>(listing.billing_interval ?? 'month');
  const [trial, setTrial] = useState(listing.trial_days);
  const { busy, act } = useAction(setError);
  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      <div className="panel-row">
        <select aria-label={`Pricing of ${listing.name}`} value={model} onChange={(e) => setModel(e.target.value as PricingModel)}>
          <option value="free">Free</option><option value="paid">One-time purchase</option><option value="subscription">Subscription</option>
        </select>
        {model !== 'free' ? (
          <>
            <input aria-label="Price" type="number" min="0.50" step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} />
            <select aria-label="Currency" value={currency} onChange={(e) => setCurrency(e.target.value)}>
              {CURRENCIES.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          </>
        ) : null}
        {model === 'subscription' ? (
          <>
            <select aria-label="Billing interval" value={interval} onChange={(e) => setInterval(e.target.value as 'month' | 'year')}>
              <option value="month">Monthly</option><option value="year">Yearly</option>
            </select>
            <label>Trial days <input aria-label="Trial days" type="number" min={0} max={90} value={trial} onChange={(e) => setTrial(Number(e.target.value))} /></label>
          </>
        ) : null}
        <button type="button" className="button-secondary panel-button-sm" disabled={busy}
          onClick={() => {
            void act(async () => {
              const cents = model === 'free' ? 0 : Math.round(Number(amount) * 100);
              await updateListing(requestAuthenticated, listing.id, {
                pricing_model: model, price_cents: cents,
                ...(model !== 'free' ? { currency } : {}),
                ...(model === 'subscription' ? { billing_interval: interval, trial_days: trial } : {}),
              });
              onSaved();
            });
          }}>
          Save pricing
        </button>
      </div>
      <p className="panel-muted">Price changes apply to new buyers only. A subscription listing cannot leave the subscription model while it has active subscribers.</p>
    </div>
  );
}

/** Admin: commission the platform retained on marketplace sales. */
export function MarketplaceCommission(): ReactElement {
  const data = useLoader((r) => adminCommission(r));
  return (
    <Card title="Marketplace commission">
      <ErrorNote message={data.error} />
      {data.data && data.data.length === 0 ? <Empty>No marketplace sales yet.</Empty> : null}
      {(data.data ?? []).map((c) => (
        <div key={c.currency} className="panel-row">
          <strong>{c.currency}</strong>
          <span>gross {money(c.gross_cents, c.currency)}</span>
          <span><b>commission {money(c.commission_cents, c.currency)}</b></span>
          <span>publishers {money(c.publisher_net_cents, c.currency)}</span>
          <span className="panel-muted">refunded {money(c.reversed_gross_cents, c.currency)} · {c.entries} entries</span>
        </div>
      ))}
    </Card>
  );
}

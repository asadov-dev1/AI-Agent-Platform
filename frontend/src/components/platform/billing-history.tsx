'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import { downloadInvoice, listInvoices, listPayments } from '@/lib/api/billing';
import { money } from '@/lib/billing-format';
import { useAction, useLoader } from '@/lib/use-loader';

/** Invoices (with downloadable records) and payment history. */
export function BillingHistory({ orgId }: { orgId?: number }): ReactElement {
  const { getAccessToken } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const invoices = useLoader((req) => listInvoices(req, orgId), [orgId]);
  const payments = useLoader((req) => listPayments(req, orgId), [orgId]);
  const { busy, act } = useAction(setError);

  return (
    <>
      <ErrorNote message={error ?? invoices.error ?? payments.error} />
      <Card title="Invoices">
        {invoices.loading && !invoices.data ? <Loading /> : null}
        {invoices.data && invoices.data.length === 0 ? <Empty>No invoices yet.</Empty> : null}
        {(invoices.data ?? []).map((i) => (
          <div key={i.id} className="panel-row">
            <strong>{i.number ?? `#${i.id}`}</strong>
            <Badge value={i.status} />
            <span>{money(i.total_cents, i.currency)}</span>
            <span className="panel-muted">{formatDate(i.issued_at ?? i.created_at)}</span>
            {i.amount_refunded_cents > 0 ? <span className="panel-muted">refunded {money(i.amount_refunded_cents, i.currency)}</span> : null}
            <button type="button" className="button-secondary panel-button-sm" disabled={busy} aria-label={`Download invoice ${i.number ?? i.id}`}
              onClick={() => void act(() => downloadInvoice(getAccessToken(), i.id, 'html', orgId))}>Download</button>
            {i.hosted_invoice_url ? <a className="button-quiet panel-button-sm" href={i.hosted_invoice_url} target="_blank" rel="noopener noreferrer">View online</a> : null}
          </div>
        ))}
      </Card>
      <Card title="Payment history">
        {payments.data && payments.data.length === 0 ? <Empty>No payments yet.</Empty> : null}
        {(payments.data ?? []).map((p) => (
          <div key={p.id} className="panel-row">
            <span>{formatDate(p.created_at)}</span>
            <span>{money(p.amount_cents, p.currency)}</span>
            <Badge value={p.status} />
            {p.failure_code ? <span className="panel-muted">{p.failure_code}</span> : null}
          </div>
        ))}
      </Card>
    </>
  );
}

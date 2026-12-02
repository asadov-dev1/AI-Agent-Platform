'use client';

import type { ReactElement } from 'react';

import { Badge, Card, ErrorNote, formatBytes, formatDate, Loading } from '@/components/ui/panel';
import { getOpsSummary } from '@/lib/api/ops';
import { saDashboard } from '@/lib/api/super-admin';
import { useLoader } from '@/lib/use-loader';

const entries = (o: Record<string, number> | undefined) => Object.entries(o ?? {}).map(([k, v]) => `${k}: ${v}`).join(' · ') || '—';
const usd = (cents: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(cents / 100);

function Stat({ label, value }: { label: string; value: string | number }): ReactElement {
  return <div className="panel-card sa-stat"><span className="panel-muted">{label}</span><strong>{value}</strong></div>;
}

export function SaDashboard(): ReactElement {
  const dash = useLoader((r) => saDashboard(r), [], 20000);
  const ops = useLoader((r) => getOpsSummary(r), [], 20000);
  const d = dash.data;
  const o = ops.data as Record<string, any> | null; // eslint-disable-line @typescript-eslint/no-explicit-any
  return (
    <>
      <ErrorNote message={dash.error} />
      {!d ? <Loading /> : (
        <>
          <div className="panel-grid">
            <Stat label="Users (active)" value={`${d.users.total} (${d.users.active})`} />
            <Stat label="New users 24h" value={d.users.new_last_24h} />
            <Stat label="Suspended / deleted" value={`${d.platform.users_suspended} / ${d.platform.users_deleted}`} />
            <Stat label="Organizations" value={entries(d.platform.organizations)} />
            <Stat label="Projects · workflows" value={`${d.platform.projects} · ${d.platform.workflows}`} />
            <Stat label="Custom agents (pending review)" value={`${d.agents.custom_total} (${d.agents.pending_review})`} />
            <Stat label="Executions 24h" value={d.executions.last_24h} />
            <Stat label="Tokens / cost 24h" value={`${d.usage_last_24h.total_tokens.toLocaleString('en-US')} / $${d.usage_last_24h.total_cost_usd}`} />
            <Stat label="Files" value={`${d.files.total} · ${formatBytes(d.files.total_bytes)}`} />
            <Stat label="Marketplace listings" value={entries(d.platform.marketplace_listings)} />
            <Stat label="Revenue 30d (subscriptions, net)" value={usd(d.revenue_last_30d.subscription_net_cents)} />
            <Stat label="Marketplace gross 30d" value={usd(d.revenue_last_30d.marketplace_gross_cents)} />
            <Stat label="Unread contact messages" value={d.platform.contact_new} />
          </div>
          <Card title="Queues and background work">
            <p>Executions — {entries(d.executions.by_status)}</p>
            <p>Jobs — {entries(d.jobs.by_status)}</p>
            <p>Workflow runs — {entries(d.workflow_runs.by_status)}</p>
            <p>Outbox — {entries(d.outbox.by_status)}{d.outbox.oldest_pending_age_seconds != null ? ` · oldest pending ${Math.round(d.outbox.oldest_pending_age_seconds)}s` : ''}</p>
          </Card>
        </>
      )}
      <Card title="Live system health">
        <ErrorNote message={ops.error} />
        {!o ? <Loading /> : (
          <div className="panel-stack">
            <p>Workers: {o.workers?.count ?? '—'} · Queue depth: {o.queues?.total ?? '—'}</p>
            <p>Database connections: {o.database?.connections ?? '—'} / {o.database?.max_connections ?? '—'}</p>
            <div className="panel-row">Circuit breakers: {(o.circuits ?? []).length === 0 ? <span className="panel-muted">none tracked</span> : (o.circuits as { name: string; state: string }[]).map((c) => <span key={c.name}>{c.name} <Badge value={c.state === 'closed' ? 'ok' : c.state} /></span>)}</div>
          </div>
        )}
      </Card>
      {d ? (
        <Card title="Recent security and privileged events">
          <div className="table-scroll"><table className="data-table"><thead><tr><th>When</th><th>Action</th><th>Outcome</th><th>Actor</th></tr></thead>
            <tbody>{d.recent_security_events.map((e: { id: number; action: string; outcome: string; actor_user_id: number | null; created_at: string }) => (
              <tr key={e.id}><td>{formatDate(e.created_at)}</td><td className="panel-mono">{e.action}</td><td><Badge value={e.outcome} /></td><td>{e.actor_user_id ?? 'system'}</td></tr>
            ))}</tbody></table></div>
        </Card>
      ) : null}
    </>
  );
}

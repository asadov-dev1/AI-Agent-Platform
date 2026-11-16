'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, Loading } from '@/components/ui/panel';
import { getKeyUsage, getUsageSummary, listKeys, type KeyUsageDay } from '@/lib/api/developer';
import { getMyQuota } from '@/lib/api/platform';
import { useLoader } from '@/lib/use-loader';

const pct = (used: number, limit: number): number => (limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0);

export function DeveloperUsage(): ReactElement {
  const { requestAuthenticated } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const quota = useLoader((r) => getMyQuota(r));
  const summary = useLoader((r) => getUsageSummary(r));
  const perKey = useLoader(async (r) => {
    const keys = await listKeys(r);
    const rows = await Promise.all(keys.map(async (k) => {
      try {
        const u = await getKeyUsage(r, k.id);
        return { key: k, days: u.days };
      } catch (caught) {
        setError(caught instanceof Error ? caught.message : 'Could not load key usage.');
        return { key: k, days: [] as KeyUsageDay[] };
      }
    }));
    return rows;
  }, [requestAuthenticated], 30000);

  const q = quota.data;
  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? quota.error ?? perKey.error} />
      <Card title="Account quota (shared by the web app, SDKs and every key)">
        {quota.loading && !q ? <Loading /> : null}
        {q ? (
          <div className="panel-stack">
            <div>Tokens this month: {q.monthly_tokens_used.toLocaleString()} / {q.monthly_token_limit.toLocaleString()}
              <div className="progress-bar" role="progressbar" aria-valuenow={pct(q.monthly_tokens_used, q.monthly_token_limit)} aria-valuemin={0} aria-valuemax={100}><span style={{ width: `${pct(q.monthly_tokens_used, q.monthly_token_limit)}%` }} /></div></div>
            <div>Messages today: {q.daily_messages_used} / {q.daily_message_limit}
              <div className="progress-bar" role="progressbar" aria-valuenow={pct(q.daily_messages_used, q.daily_message_limit)} aria-valuemin={0} aria-valuemax={100}><span style={{ width: `${pct(q.daily_messages_used, q.daily_message_limit)}%` }} /></div></div>
            <div>Spend this month: ${q.monthly_cost_used_usd} of ${q.monthly_cost_limit_usd}</div>
          </div>
        ) : null}
        {summary.data ? <p className="panel-muted">All time: {summary.data.total_messages} messages · {summary.data.total_tokens.toLocaleString()} tokens · ${summary.data.total_cost_usd}</p> : null}
      </Card>
      <Card title="Requests per key (last 14 days)">
        {perKey.loading && !perKey.data ? <Loading /> : null}
        {perKey.data && perKey.data.length === 0 ? <Empty>Create an API key to see request usage.</Empty> : null}
        {perKey.data && perKey.data.length > 0 ? (
          <div className="table-scroll">
            <table className="data-table">
              <thead><tr><th>Key</th><th>Status</th><th>Requests</th><th>Denied</th><th>Rate limited</th><th>Limit</th></tr></thead>
              <tbody>
                {perKey.data.map(({ key, days }) => (
                  <tr key={key.id}>
                    <td>{key.name} <code className="panel-mono">{key.key_prefix}…</code></td>
                    <td><Badge value={key.status} /></td>
                    <td>{days.reduce((n, d) => n + d.requests, 0)}</td>
                    <td>{days.reduce((n, d) => n + d.denied, 0)}</td>
                    <td>{days.reduce((n, d) => n + d.rate_limited, 0)}</td>
                    <td>{key.rate_limit_per_minute}/min</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
        <p className="panel-muted">Request counters are operational data and may reset; token and cost accounting above is the durable record.</p>
      </Card>
    </div>
  );
}

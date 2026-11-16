'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { getOverview, getPlatformMetrics, getUserQuota, listAdminUsers, listAuditLogs, setUserQuota, updateAdminUser } from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';
import type { AdminUser, QuotaStatus } from '@/types/platform';
import { Badge, Card, Empty, ErrorNote, formatBytes, formatDate, Loading, PanelPage } from '@/components/ui/panel';

function Stat({ label, value }: { label: string; value: string | number }): ReactElement {
  return <div className="panel-card"><span className="panel-muted">{label}</span><strong style={{ fontSize: '1.4rem' }}>{value}</strong></div>;
}
const entries = (o: Record<string, number>) => Object.entries(o).map(([k, v]) => `${k}: ${v}`).join(' · ') || '—';

export function AdminPanel(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState('');
  const [outcome, setOutcome] = useState('');
  const [action, setAction] = useState('');
  const [quotaUser, setQuotaUser] = useState<AdminUser | null>(null);
  const [quota, setQuota] = useState<QuotaStatus | null>(null);
  const [limits, setLimits] = useState({ tokens: '', cost: '', messages: '' });
  const { busy, act } = useAction(setError);
  const overview = useLoader((req) => getOverview(req), [], 15000);
  const metrics = useLoader((req) => getPlatformMetrics(req, 24));
  const users = useLoader((req) => listAdminUsers(req, search || undefined), [search]);
  const audit = useLoader((req) => listAuditLogs(req, { action: action || undefined, outcome: outcome || undefined }), [action, outcome]);

  const change = async (user: AdminUser, patch: { role?: 'user' | 'admin'; is_active?: boolean }) => {
    setError(null);
    if (await act(() => updateAdminUser(r, user.id, patch))) { await users.reload(); await audit.reload(); }
  };
  const openQuota = async (user: AdminUser) => {
    setQuotaUser(user);
    await act(async () => {
      const q = await getUserQuota(r, user.id);
      setQuota(q);
      setLimits({ tokens: q.has_override ? String(q.monthly_token_limit) : '', cost: q.has_override ? q.monthly_cost_limit_usd : '', messages: q.has_override ? String(q.daily_message_limit) : '' });
    });
  };
  const saveQuota = async () => {
    if (!quotaUser) return;
    const num = (s: string) => (s.trim() === '' ? null : Number(s));
    if (await act(async () => setQuota(await setUserQuota(r, quotaUser.id, {
      monthly_token_limit: num(limits.tokens), monthly_cost_limit_usd: limits.cost.trim() === '' ? null : limits.cost.trim(), daily_message_limit: num(limits.messages),
    })))) await audit.reload();
  };

  const o = overview.data;
  return (
    <PanelPage title="Administration" description="Platform health, accounts, usage limits and the audit trail.">
      <ErrorNote message={error ?? overview.error ?? users.error} />
      {overview.loading && !o ? <Loading /> : null}
      {o ? (
        <div className="panel-grid">
          <Stat label="Users (active)" value={`${o.users.total} (${o.users.active})`} />
          <Stat label="Administrators" value={o.users.admins} />
          <Stat label="Executions last 24h" value={o.executions.last_24h} />
          <Stat label="Tokens last 24h" value={o.usage_last_24h.total_tokens} />
          <Stat label="Cost last 24h" value={`$${o.usage_last_24h.total_cost_usd}`} />
          <Stat label="Files" value={`${o.files.total} · ${formatBytes(o.files.total_bytes)}`} />
          <Stat label="Memories" value={o.memories.total} />
          <Stat label="Agents awaiting review" value={o.agents.pending_review} />
        </div>
      ) : null}
      {o ? (
        <Card title="Queues and jobs">
          <span>Executions — {entries(o.executions.by_status)}</span>
          <span>Outbox — {entries(o.outbox.by_status)}{o.outbox.oldest_pending_age_seconds !== null ? ` · oldest pending ${Math.round(o.outbox.oldest_pending_age_seconds)}s` : ''}</span>
          <span>Background jobs — {entries(o.jobs.by_status)}</span>
          <span>Workflow runs — {entries(o.workflow_runs.by_status)}</span>
          <span className="panel-muted">Updated {formatDate(o.generated_at)}</span>
        </Card>
      ) : null}
      {metrics.data ? <Card title="Execution metrics (platform, 24h)"><pre className="panel-pre">{JSON.stringify(metrics.data, null, 2)}</pre></Card> : null}

      <Card title="Users" actions={<input aria-label="Search users" className="field-control" style={{ width: '14rem' }} placeholder="Username prefix" value={search} onChange={(e) => setSearch(e.target.value)} />}>
        {users.data && users.data.length === 0 ? <Empty>No users match.</Empty> : null}
        <div className="table-scroll"><table className="data-table">
          <thead><tr><th>ID</th><th>Username</th><th>Role</th><th>Status</th><th>Created</th><th><span className="visually-hidden">Actions</span></th></tr></thead>
          <tbody>{users.data?.map((u) => (
            <tr key={u.id}>
              <td>{u.id}</td><td>{u.username}</td><td><Badge value={u.role} /></td><td><Badge value={u.is_active ? 'active' : 'disabled'} /></td><td>{formatDate(u.created_at)}</td>
              <td className="panel-row">
                <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void change(u, { role: u.role === 'admin' ? 'user' : 'admin' })}>{u.role === 'admin' ? 'Demote' : 'Make admin'}</button>
                <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void change(u, { is_active: !u.is_active })}>{u.is_active ? 'Disable' : 'Enable'}</button>
                <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void openQuota(u)}>Quota</button>
              </td>
            </tr>
          ))}</tbody>
        </table></div>
      </Card>

      {quotaUser && quota ? (
        <Card title={`Quota — ${quotaUser.username}`} actions={<button type="button" className="button-quiet panel-button-sm" onClick={() => { setQuotaUser(null); setQuota(null); }}>Close</button>}>
          <span className="panel-muted">Used this month: {quota.monthly_tokens_used} tokens, ${quota.monthly_cost_used_usd} · today: {quota.daily_messages_used} messages{quota.exceeded ? ` · LIMIT REACHED (${quota.exceeded})` : ''}</span>
          <span className="panel-muted">Leave a field empty to inherit the platform default; 0 means unlimited.</span>
          <div className="panel-row">
            <label className="visually-hidden" htmlFor="q-tokens">Monthly token limit</label>
            <input id="q-tokens" className="field-control" style={{ width: '12rem' }} placeholder="Monthly tokens" inputMode="numeric" value={limits.tokens} onChange={(e) => setLimits({ ...limits, tokens: e.target.value })} />
            <label className="visually-hidden" htmlFor="q-cost">Monthly cost limit USD</label>
            <input id="q-cost" className="field-control" style={{ width: '12rem' }} placeholder="Monthly cost (USD)" inputMode="decimal" value={limits.cost} onChange={(e) => setLimits({ ...limits, cost: e.target.value })} />
            <label className="visually-hidden" htmlFor="q-msgs">Daily message limit</label>
            <input id="q-msgs" className="field-control" style={{ width: '12rem' }} placeholder="Daily messages" inputMode="numeric" value={limits.messages} onChange={(e) => setLimits({ ...limits, messages: e.target.value })} />
            <button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => void saveQuota()}>Save</button>
          </div>
        </Card>
      ) : null}

      <Card title="Audit log" actions={
        <div className="panel-row">
          <input aria-label="Filter by action" className="field-control" style={{ width: '12rem' }} placeholder="Action, e.g. auth.login" value={action} onChange={(e) => setAction(e.target.value)} />
          <select aria-label="Filter by outcome" className="field-control" style={{ width: 'auto' }} value={outcome} onChange={(e) => setOutcome(e.target.value)}>
            <option value="">Any outcome</option><option value="success">success</option><option value="failure">failure</option><option value="denied">denied</option>
          </select>
        </div>}>
        {audit.data && audit.data.length === 0 ? <Empty>No entries.</Empty> : null}
        <div className="table-scroll"><table className="data-table">
          <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Resource</th><th>Outcome</th><th>IP</th></tr></thead>
          <tbody>{audit.data?.map((a) => (
            <tr key={a.id}><td>{formatDate(a.created_at)}</td><td>{a.actor_user_id ?? '—'}</td><td>{a.action}</td><td>{a.resource_type ? `${a.resource_type} ${a.resource_id ?? ''}` : '—'}</td><td><Badge value={a.outcome} /></td><td>{a.ip_address ?? '—'}</td></tr>
          ))}</tbody>
        </table></div>
      </Card>
    </PanelPage>
  );
}

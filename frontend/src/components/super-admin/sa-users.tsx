'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import type { ConfirmRequest } from '@/components/super-admin/confirm';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  saDelete, saForceReset, saReactivate, saRestore, saRevokeKeys, saRevokeSessions, saSetRole, saSuspend, saUser, saUsers,
  type SaUser,
} from '@/lib/api/super-admin';
import { getUserQuota, setUserQuota } from '@/lib/api/platform';
import { useLoader } from '@/lib/use-loader';

function statusOf(u: SaUser): string {
  return u.deleted_at ? 'deleted' : u.is_active ? 'active' : 'suspended';
}

export function SaUsers({ confirm, selfId }: { confirm: (r: ConfirmRequest) => void; selfId: number }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [search, setSearch] = useState('');
  const [status, setStatus] = useState('');
  const [role, setRole] = useState('');
  const [selected, setSelected] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const users = useLoader((req) => saUsers(req, { search: search.trim() || undefined, status, role }), [search, status, role]);
  const detail = useLoader((req) => (selected ? saUser(req, selected) : Promise.resolve(null)), [selected]);
  const quota = useLoader((req) => (selected ? getUserQuota(req, selected) : Promise.resolve(null)), [selected]);
  const [limits, setLimits] = useState({ tokens: '', cost: '', messages: '' });

  const run = async (fn: () => Promise<unknown>, done: string) => {
    setError(null); setNotice(null);
    try { await fn(); setNotice(done); await users.reload(); await detail.reload(); } catch (e) { setError(e instanceof Error ? e.message : 'Action failed'); throw e; }
  };
  const u = detail.data;
  const isSelf = u?.id === selfId;

  return (
    <div className="sa-split">
      <Card title="Accounts">
        <div className="panel-row">
          <input className="field-control" placeholder="Search username or email" value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Search accounts" maxLength={64} />
          <select className="field-control" value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status filter"><option value="">Any status</option><option value="active">Active</option><option value="suspended">Suspended</option><option value="deleted">Deleted</option></select>
          <select className="field-control" value={role} onChange={(e) => setRole(e.target.value)} aria-label="Role filter"><option value="">Any role</option><option value="user">User</option><option value="admin">Admin</option><option value="superadmin">Super admin</option></select>
        </div>
        <ErrorNote message={users.error} />
        {users.loading && !users.data ? <Loading /> : users.data?.length === 0 ? <Empty>No accounts match.</Empty> : (
          <div className="table-scroll"><table className="data-table"><thead><tr><th>ID</th><th>Username</th><th>Role</th><th>Status</th><th>Created</th></tr></thead>
            <tbody>{users.data?.map((x) => (
              <tr key={x.id} aria-selected={x.id === selected}><td>{x.id}</td><td><button type="button" className="button-quiet" onClick={() => { setSelected(x.id); setSecret(null); setNotice(null); }}>{x.username}</button></td><td>{x.role}</td><td><Badge value={statusOf(x)} /></td><td>{formatDate(x.created_at)}</td></tr>
            ))}</tbody></table></div>
        )}
      </Card>
      <Card title={u ? `Account #${u.id}: ${u.username}` : 'Account details'}>
        <ErrorNote message={error ?? detail.error} />
        {notice ? <div className="badge badge-ok" role="status">{notice}</div> : null}
        {secret ? (
          <div className="sa-secret" role="alert">
            <strong>Temporary password (shown once):</strong> <code className="panel-mono">{secret}</code>
            <p className="panel-muted">Give it to the user through a secure channel. They must change it at sign-in. It is not stored or logged.</p>
            <button type="button" className="button-secondary" onClick={() => setSecret(null)}>I have recorded it</button>
          </div>
        ) : null}
        {!selected ? <Empty>Select an account to inspect it.</Empty> : !u ? <Loading /> : (
          <div className="panel-stack">
            <p>Role <strong>{u.role}</strong> · <Badge value={statusOf(u)} /> · MFA {u.mfa_enabled ? 'on' : 'off'} · {u.active_sessions} active sessions{u.must_change_password ? ' · password change pending' : ''}</p>
            <p className="panel-muted">Usage (30 days): {u.usage_30d.total_tokens.toLocaleString('en-US')} tokens · {u.usage_30d.executions} executions</p>
            {isSelf ? <p className="panel-muted">This is your own account. Destructive actions are disabled here; use account settings.</p> : null}
            <div className="panel-row">
              <label className="field-label">Role
                <select className="field-control" value={u.role} disabled={isSelf} onChange={(e) => {
                  const next = e.target.value;
                  confirm({ title: `Change role to ${next}?`, body: next === 'superadmin' ? 'Super administrators can change every platform setting and every account.' : `The account’s permissions change on its next request.`, confirmLabel: 'Change role', danger: next === 'superadmin', onConfirm: () => run(() => saSetRole(r, u.id, next), `Role changed to ${next}`) });
                }}><option value="user">user</option><option value="admin">admin</option><option value="superadmin">superadmin</option></select>
              </label>
            </div>
            <div className="panel-row">
              {u.deleted_at ? (
                <button type="button" className="button-secondary" onClick={() => confirm({ title: 'Restore account?', body: 'The account is reactivated and must choose a new password at sign-in.', confirmLabel: 'Restore', onConfirm: () => run(() => saRestore(r, u.id), 'Account restored') })}>Restore</button>
              ) : u.is_active ? (
                <button type="button" className="button-secondary" disabled={isSelf} onClick={() => confirm({ title: `Suspend ${u.username}?`, body: 'Sign-in is blocked and every session ends immediately. Data is kept; you can reactivate later.', confirmLabel: 'Suspend', danger: true, withReason: true, onConfirm: (reason) => run(() => saSuspend(r, u.id, reason), 'Account suspended') })}>Suspend</button>
              ) : (
                <button type="button" className="button-secondary" onClick={() => run(() => saReactivate(r, u.id), 'Account reactivated').catch(() => undefined)}>Reactivate</button>
              )}
              <button type="button" className="button-secondary" onClick={() => confirm({ title: 'End all sessions?', body: 'Every device is signed out immediately.', confirmLabel: 'End sessions', onConfirm: () => run(() => saRevokeSessions(r, u.id), 'Sessions ended') })}>Revoke sessions</button>
              <button type="button" className="button-secondary" onClick={() => confirm({ title: 'Revoke all API keys?', body: 'Integrations using these keys stop working at once. This cannot be undone; the user must create new keys.', confirmLabel: 'Revoke keys', danger: true, onConfirm: () => run(() => saRevokeKeys(r, u.id), 'API keys revoked') })}>Revoke API keys</button>
              <button type="button" className="button-secondary" disabled={isSelf} onClick={() => confirm({ title: 'Force a password reset?', body: 'A one-time temporary password is generated and shown to you once; all sessions end and the user must choose a new password.', confirmLabel: 'Reset password', danger: true, onConfirm: () => run(async () => setSecret((await saForceReset(r, u.id)).temporary_password), 'Password reset') })}>Force password reset</button>
              {!u.deleted_at ? <button type="button" className="button-secondary sa-danger" disabled={isSelf} onClick={() => confirm({ title: `Delete ${u.username}?`, body: 'Soft delete: the account is disabled, sessions and API keys are revoked, data is retained. Reversible with Restore.', confirmLabel: 'Delete account', danger: true, withReason: true, typeToConfirm: u.username, onConfirm: (reason) => run(() => saDelete(r, u.id, u.username, reason), 'Account deleted (soft)') })}>Delete</button> : null}
            </div>
            <h3 className="panel-card-title">Quota override</h3>
            {quota.data ? (
              <>
                <p className="panel-muted">Tokens {quota.data.monthly_tokens_used}/{quota.data.monthly_token_limit || '∞'} · cost ${quota.data.monthly_cost_used_usd}/{quota.data.monthly_cost_limit_usd} · messages today {quota.data.daily_messages_used}/{quota.data.daily_message_limit || '∞'}{quota.data.has_override ? ' (override)' : ' (platform default)'}</p>
                <div className="panel-row">
                  <input className="field-control" placeholder="Monthly tokens (0 = ∞)" inputMode="numeric" value={limits.tokens} onChange={(e) => setLimits({ ...limits, tokens: e.target.value })} aria-label="Monthly token limit" />
                  <input className="field-control" placeholder="Monthly cost USD" inputMode="decimal" value={limits.cost} onChange={(e) => setLimits({ ...limits, cost: e.target.value })} aria-label="Monthly cost limit" />
                  <input className="field-control" placeholder="Daily messages" inputMode="numeric" value={limits.messages} onChange={(e) => setLimits({ ...limits, messages: e.target.value })} aria-label="Daily message limit" />
                  <button type="button" className="button-secondary" onClick={() => run(async () => {
                    const num = (s: string) => (s.trim() === '' ? null : Number(s));
                    await setUserQuota(r, u.id, { monthly_token_limit: num(limits.tokens), monthly_cost_limit_usd: limits.cost.trim() || null, daily_message_limit: num(limits.messages) });
                    await quota.reload();
                  }, 'Quota saved').catch(() => undefined)}>Save quota</button>
                </div>
                <p className="panel-muted">Empty fields inherit the platform default; all empty removes the override.</p>
              </>
            ) : <Loading />}
            <h3 className="panel-card-title">API keys</h3>
            {u.api_keys.length === 0 ? <Empty>No API keys.</Empty> : <ul>{u.api_keys.map((k) => <li key={k.id}><span className="panel-mono">{k.prefix}…</span> {k.name} {k.revoked ? <Badge value="revoked" /> : null} <span className="panel-muted">last used {formatDate(k.last_used_at)}</span></li>)}</ul>}
            <h3 className="panel-card-title">Organizations</h3>
            {u.organizations.length === 0 ? <Empty>None.</Empty> : <ul>{u.organizations.map((o) => <li key={o.id}>{o.name} — {o.role} <Badge value={o.status} /></li>)}</ul>}
            <h3 className="panel-card-title">Recent activity</h3>
            {u.recent_activity.length === 0 ? <Empty>No recorded activity.</Empty> : <ul>{u.recent_activity.map((a) => <li key={a.id}><span className="panel-mono">{a.action}</span> <Badge value={a.outcome} /> <span className="panel-muted">{formatDate(a.created_at)}</span></li>)}</ul>}
          </div>
        )}
      </Card>
    </div>
  );
}

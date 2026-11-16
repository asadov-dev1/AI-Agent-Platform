'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import {
  can, changeMemberRole, inviteMember, listMembers, listOrgInvitations, memberActivity, removeMember,
  revokeInvitation, transferOwnership, type AssignableRole, type Organization,
} from '@/lib/api/organizations';
import { useAction, useLoader } from '@/lib/use-loader';

export const ROLES: AssignableRole[] = ['admin', 'developer', 'member', 'viewer'];
const RANK: Record<string, number> = { owner: 0, admin: 1, developer: 2, member: 3, viewer: 4 };

export function OrganizationMembers({ org, userId, onChanged }: { org: Organization; userId: number | null; onChanged: () => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [username, setUsername] = useState('');
  const [role, setRole] = useState<AssignableRole>('member');
  const [transferTo, setTransferTo] = useState('');
  const [password, setPassword] = useState('');
  const members = useLoader((req) => listMembers(req, org.id), [org.id]);
  const activity = useLoader((req) => (can(org, 'org:audit:read') ? memberActivity(req, org.id) : Promise.resolve([])), [org.id]);
  const invites = useLoader((req) => (can(org, 'org:members:invite') ? listOrgInvitations(req, org.id) : Promise.resolve([])), [org.id]);
  const { busy, act } = useAction(setError);
  const activityByUser = new Map((activity.data ?? []).map((a) => [a.user_id, a]));
  const mine = RANK[org.role] ?? 99;

  const invite = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (await act(() => inviteMember(r, org.id, username.trim(), role))) { setUsername(''); await invites.reload(); }
  };
  const doTransfer = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    if (await act(() => transferOwnership(r, org.id, Number(transferTo), password))) { setPassword(''); setTransferTo(''); onChanged(); }
  };

  return (
    <div className="panel-stack">
      <ErrorNote message={error ?? members.error} />
      {can(org, 'org:members:invite') ? (
        <Card title="Invite a member">
          <form className="panel-row" onSubmit={(e) => void invite(e)}>
            <label className="auth-label" htmlFor="invite-username">Username</label>
            <input id="invite-username" className="field-control" style={{ width: '14rem' }} value={username} onChange={(e) => setUsername(e.target.value)} required maxLength={64} />
            <label className="auth-label" htmlFor="invite-role">Role</label>
            <select id="invite-role" className="field-control" style={{ width: '10rem' }} value={role} onChange={(e) => setRole(e.target.value as AssignableRole)}>
              {ROLES.filter((x) => RANK[x] > mine).map((x) => <option key={x} value={x}>{x}</option>)}
            </select>
            <button type="submit" className="button-primary panel-button-sm" disabled={busy || !username.trim()}>Send invitation</button>
          </form>
          <p className="panel-muted">The invitee accepts from their own account, so there is no link to leak. Invitations expire after 7 days.</p>
          {invites.data && invites.data.filter((i) => i.status === 'pending').length > 0 ? (
            <div className="table-scroll"><table className="data-table">
              <thead><tr><th>Invitee</th><th>Role</th><th>Expires</th><th /></tr></thead>
              <tbody>
                {invites.data.filter((i) => i.status === 'pending').map((i) => (
                  <tr key={i.id}><td>{i.invitee_username}</td><td>{i.role}</td><td>{formatDate(i.expires_at)}</td>
                    <td><button type="button" className="button-secondary panel-button-sm" disabled={busy}
                      onClick={() => void act(() => revokeInvitation(r, org.id, i.id)).then(() => invites.reload())}>Revoke</button></td></tr>
                ))}
              </tbody>
            </table></div>
          ) : null}
        </Card>
      ) : null}

      <Card title={`Members${members.data ? ` (${members.data.length})` : ''}`}>
        {members.loading && !members.data ? <Loading /> : null}
        {members.data && members.data.length === 0 ? <Empty>No members.</Empty> : null}
        {members.data ? (
          <div className="table-scroll"><table className="data-table">
            <thead><tr><th>User</th><th>Role</th><th>Joined</th>{activity.data && activity.data.length ? <><th>Events (30d)</th><th>Last active</th><th>Tokens (30d)</th></> : null}<th /></tr></thead>
            <tbody>
              {members.data.map((m) => {
                const a = activityByUser.get(m.user_id);
                const manageable = m.role !== 'owner' && m.user_id !== userId && RANK[m.role] > mine;
                return (
                  <tr key={m.user_id}>
                    <td>{m.username}{m.user_id === userId ? ' (you)' : ''}</td>
                    <td>
                      {manageable && can(org, 'org:members:role') ? (
                        <select aria-label={`Role of ${m.username}`} className="field-control" value={m.role} disabled={busy}
                          onChange={(e) => void act(() => changeMemberRole(r, org.id, m.user_id, e.target.value as AssignableRole)).then(() => members.reload())}>
                          {ROLES.filter((x) => RANK[x] > mine).map((x) => <option key={x} value={x}>{x}</option>)}
                        </select>
                      ) : <Badge value={m.role} />}
                    </td>
                    <td>{formatDate(m.joined_at)}</td>
                    {activity.data && activity.data.length ? <><td>{a?.audit_events ?? 0}</td><td>{formatDate(a?.last_event_at ?? null)}</td><td>{a?.tokens ?? 0}</td></> : null}
                    <td>
                      {manageable && can(org, 'org:members:remove') ? (
                        <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                          onClick={() => void act(() => removeMember(r, org.id, m.user_id)).then(() => members.reload())}>Remove</button>
                      ) : null}
                      {m.user_id === userId && m.role !== 'owner' ? (
                        <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                          onClick={() => void act(() => removeMember(r, org.id, m.user_id)).then(onChanged)}>Leave</button>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table></div>
        ) : null}
      </Card>

      {can(org, 'org:ownership:transfer') ? (
        <Card title="Transfer ownership">
          <form className="panel-row" onSubmit={(e) => void doTransfer(e)} aria-label="Transfer ownership">
            <label className="auth-label" htmlFor="transfer-to">New owner</label>
            <select id="transfer-to" className="field-control" style={{ width: '14rem' }} value={transferTo} onChange={(e) => setTransferTo(e.target.value)} required>
              <option value="">Choose a member…</option>
              {(members.data ?? []).filter((m) => m.user_id !== userId).map((m) => <option key={m.user_id} value={m.user_id}>{m.username} ({m.role})</option>)}
            </select>
            <label className="auth-label" htmlFor="transfer-password">Your password</label>
            <input id="transfer-password" className="field-control" type="password" autoComplete="current-password" style={{ width: '12rem' }} value={password} onChange={(e) => setPassword(e.target.value)} required />
            <button type="submit" className="button-secondary panel-button-sm" disabled={busy || !transferTo || !password}>Transfer</button>
          </form>
          <p className="panel-muted">You become an administrator. This cannot be undone by you.</p>
        </Card>
      ) : null}
    </div>
  );
}

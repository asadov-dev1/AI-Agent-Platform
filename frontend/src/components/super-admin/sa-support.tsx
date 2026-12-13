'use client';

import { useState, type ReactElement } from 'react';

import { MessageContent } from '@/components/chat/message-content';
import { useAuth } from '@/components/providers/auth-provider';
import type { ConfirmRequest } from '@/components/super-admin/confirm';
import { Badge, Card, Empty, ErrorNote, Loading, formatDate } from '@/components/ui/panel';
import {
  saGrantConversations, saGrantMessages, saGrants, saRequestGrant, saRevokeGrant, type SaGrant,
} from '@/lib/api/super-admin';
import { useLoader } from '@/lib/use-loader';

type Conv = { id: number; title: string | null; created_at: string };
type Msg = { id: number; role: string; content: string; status: string; created_at: string };

/** Consent-based support access. Nothing private is visible until the user
 * approves in their own Settings; access ends at expiry or revocation and
 * every view is audited. Credentials are never reachable here. */
export function SaSupport({ confirm, selfId }: { confirm: (r: ConfirmRequest) => void; selfId: number }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const grants = useLoader((req) => saGrants(req), [], 15000);
  const [userId, setUserId] = useState('');
  const [reason, setReason] = useState('');
  const [minutes, setMinutes] = useState(60);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<{ grant: SaGrant; convs: Conv[] } | null>(null);
  const [thread, setThread] = useState<{ id: number; messages: Msg[] } | null>(null);

  const run = async (fn: () => Promise<unknown>) => {
    setError(null);
    try { await fn(); await grants.reload(); } catch (e) { setError(e instanceof Error ? e.message : 'Request failed'); }
  };
  const request = () => run(async () => {
    const id = Number(userId);
    if (!Number.isInteger(id) || id < 1) throw new Error('Enter a numeric user id (see Users).');
    await saRequestGrant(r, id, reason, minutes);
    setReason(''); setUserId('');
  });
  const view = (g: SaGrant) => run(async () => { setThread(null); setOpen({ grant: g, convs: await saGrantConversations(r, g.id) }); });
  const openThread = (convId: number) => open && run(async () => setThread({ id: convId, messages: await saGrantMessages(r, open.grant.id, convId) }));

  return (
    <div className="panel-stack">
      <ErrorNote message={error} />
      <Card title="Request support access">
        <p className="panel-muted">The user is notified and sees your reason. Nothing is visible until they approve; the time limit starts at approval. Access is read-only conversations. Passwords, API keys, provider and integration credentials are never exposed.</p>
        <div className="panel-row">
          <label className="field-label">User id<input className="field-control" inputMode="numeric" value={userId} onChange={(e) => setUserId(e.target.value)} /></label>
          <label className="field-label">Duration
            <select className="field-control" value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
              {[15, 30, 60, 120, 240, 1440].map((m) => <option key={m} value={m}>{m < 60 ? `${m} minutes` : `${m / 60} hour${m > 60 ? 's' : ''}`}</option>)}
            </select>
          </label>
        </div>
        <label className="field-label">Reason (shown to the user, at least 10 characters)<input className="field-control" maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} /></label>
        <button type="button" className="button-primary" disabled={reason.trim().length < 10 || !userId} onClick={() => void request()}>Send request</button>
      </Card>
      <Card title="Grants">
        {!grants.data ? <Loading /> : grants.data.length === 0 ? <Empty>No support access has been requested yet.</Empty> : (
          <div className="table-scroll"><table className="data-table">
            <thead><tr><th>#</th><th>User</th><th>Requested by</th><th>Reason</th><th>Status</th><th>Expires</th><th /></tr></thead>
            <tbody>{grants.data.map((g) => (
              <tr key={g.id}>
                <td>{g.id}</td><td>{g.user_id}</td><td>{g.requested_by_username ?? '—'}</td><td>{g.reason}</td>
                <td><Badge value={g.status} /></td><td>{g.expires_at ? formatDate(g.expires_at) : '—'}</td>
                <td className="panel-row">
                  {g.status === 'approved' && g.requested_by === selfId ? <button type="button" className="button-secondary" onClick={() => void view(g)}>View conversations</button> : null}
                  {g.status === 'pending' || g.status === 'approved' ? <button type="button" className="button-quiet" onClick={() => confirm({ title: `End grant #${g.id}?`, body: 'Access ends immediately.', confirmLabel: 'Revoke', danger: true, onConfirm: () => run(() => saRevokeGrant(r, g.id)) })}>Revoke</button> : null}
                </td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
      {open ? (
        <Card title={`User ${open.grant.user_id}: conversations (read-only, audited)`} actions={<button type="button" className="button-quiet" onClick={() => { setOpen(null); setThread(null); }}>Close</button>}>
          {open.convs.length === 0 ? <Empty>This user has no conversations.</Empty> : (
            <ul className="sa-model-list">{open.convs.map((c) => <li key={c.id}><button type="button" className="button-quiet" onClick={() => void openThread(c.id)}>{c.title || `Conversation ${c.id}`}</button> <span className="panel-muted">{formatDate(c.created_at)}</span></li>)}</ul>
          )}
          {thread ? (
            <div className="panel-stack" aria-label="Messages">
              {thread.messages.map((m) => <div key={m.id} className="sa-support-msg"><Badge value={m.role} /> <span className="panel-muted">{formatDate(m.created_at)}</span><MessageContent text={m.content} /></div>)}
            </div>
          ) : null}
        </Card>
      ) : null}
    </div>
  );
}

'use client';

import { Fragment, useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import { saAudit, saContactStatus, saContacts } from '@/lib/api/super-admin';
import { useLoader } from '@/lib/use-loader';

export function SaAudit(): ReactElement {
  const [f, setF] = useState({ action: '', actor_user_id: '', resource_type: '', resource_id: '', outcome: '', request_id: '', since_hours: '' });
  const [applied, setApplied] = useState(f);
  const [open, setOpen] = useState<number | null>(null);
  const audit = useLoader((req) => saAudit(req, Object.fromEntries(Object.entries(applied).filter(([, v]) => v.trim() !== ''))), [applied]);
  const field = (k: keyof typeof f, label: string) => <input className="field-control" placeholder={label} aria-label={label} value={f[k]} maxLength={64} onChange={(e) => setF({ ...f, [k]: e.target.value })} />;
  return (
    <Card title="Audit history">
      <form className="panel-row" onSubmit={(e) => { e.preventDefault(); setApplied(f); }}>
        {field('action', 'Action prefix (e.g. superadmin.)')}{field('actor_user_id', 'Actor user id')}{field('resource_type', 'Resource type')}{field('resource_id', 'Resource id')}{field('request_id', 'Request id')}
        <select className="field-control" aria-label="Outcome" value={f.outcome} onChange={(e) => setF({ ...f, outcome: e.target.value })}><option value="">Any outcome</option><option value="success">success</option><option value="failure">failure</option><option value="denied">denied</option></select>
        <select className="field-control" aria-label="Time range" value={f.since_hours} onChange={(e) => setF({ ...f, since_hours: e.target.value })}><option value="">All time</option><option value="24">24 hours</option><option value="168">7 days</option><option value="720">30 days</option></select>
        <button className="button-primary" type="submit">Search</button>
      </form>
      <p className="panel-muted">The audit log is append-only: there is no edit or delete path, for any role.</p>
      <ErrorNote message={audit.error} />
      {!audit.data ? <Loading /> : audit.data.length === 0 ? <Empty>No matching entries.</Empty> : (
        <div className="table-scroll"><table className="data-table"><thead><tr><th>When</th><th>Action</th><th>Outcome</th><th>Actor</th><th>Target</th><th>Request</th><th /></tr></thead>
          <tbody>{audit.data.map((e) => (
            <Fragment key={e.id}>
              <tr><td>{formatDate(e.created_at)}</td><td className="panel-mono">{e.action}</td><td><Badge value={e.outcome} /></td><td>{e.actor_user_id ?? 'system'}</td><td>{e.resource_type ? `${e.resource_type}:${e.resource_id ?? ''}` : '—'}</td><td className="panel-mono">{e.request_id?.slice(0, 12) ?? '—'}</td>
                <td><button type="button" className="button-quiet panel-button-sm" aria-expanded={open === e.id} onClick={() => setOpen(open === e.id ? null : e.id)}>Details</button></td></tr>
              {open === e.id ? <tr><td colSpan={7}><pre className="panel-pre">{JSON.stringify({ ip: e.ip_address, request_id: e.request_id, ...e.details }, null, 2)}</pre></td></tr> : null}
            </Fragment>
          ))}</tbody></table></div>
      )}
    </Card>
  );
}

export function SaInbox(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [status, setStatus] = useState('new');
  const [error, setError] = useState<string | null>(null);
  const msgs = useLoader((req) => saContacts(req, status || undefined), [status]);
  const mark = async (id: number, s: string) => { setError(null); try { await saContactStatus(r, id, s); await msgs.reload(); } catch (e) { setError(e instanceof Error ? e.message : 'Failed'); } };
  return (
    <Card title="Contact, support and feedback inbox" actions={<select className="field-control" value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Message status"><option value="new">New</option><option value="handled">Handled</option><option value="spam">Spam</option><option value="">All</option></select>}>
      <ErrorNote message={error ?? msgs.error} />
      {!msgs.data ? <Loading /> : msgs.data.length === 0 ? <Empty>No messages.</Empty> : msgs.data.map((m) => (
        <article key={m.id} className="panel-card">
          <div className="panel-row"><Badge value={m.kind} /> <strong>{m.subject}</strong> <span className="panel-muted">{m.name} &lt;{m.email}&gt; · {formatDate(m.created_at)}</span></div>
          <p style={{ whiteSpace: 'pre-wrap' }}>{m.message}</p>
          <div className="panel-row">
            <a className="button-secondary panel-button-sm" href={`mailto:${encodeURIComponent(m.email)}?subject=${encodeURIComponent(`Re: ${m.subject}`)}`}>Reply by email</a>
            {m.status !== 'handled' ? <button type="button" className="button-secondary panel-button-sm" onClick={() => void mark(m.id, 'handled')}>Mark handled</button> : null}
            {m.status !== 'spam' ? <button type="button" className="button-quiet panel-button-sm" onClick={() => void mark(m.id, 'spam')}>Spam</button> : null}
            {m.status !== 'new' ? <button type="button" className="button-quiet panel-button-sm" onClick={() => void mark(m.id, 'new')}>Mark new</button> : null}
          </div>
        </article>
      ))}
    </Card>
  );
}

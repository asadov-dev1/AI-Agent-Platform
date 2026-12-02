'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import type { ConfirmRequest } from '@/components/super-admin/confirm';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading } from '@/components/ui/panel';
import { saExecutions, saJobAction, saJobs, saOrgAction, saOrgs } from '@/lib/api/super-admin';
import { useLoader } from '@/lib/use-loader';

export function SaOrganizations({ confirm }: { confirm: (r: ConfirmRequest) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [search, setSearch] = useState('');
  const [status, setStatus] = useState('');
  const orgs = useLoader((req) => saOrgs(req, { search: search.trim() || undefined, status }), [search, status]);
  return (
    <Card title="Organizations">
      <div className="panel-row">
        <input className="field-control" placeholder="Search name or slug" value={search} maxLength={64} onChange={(e) => setSearch(e.target.value)} aria-label="Search organizations" />
        <select className="field-control" value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status filter"><option value="">Any status</option><option value="active">Active</option><option value="suspended">Suspended</option><option value="deleted">Deleted</option></select>
      </div>
      <ErrorNote message={orgs.error} />
      {!orgs.data ? <Loading /> : orgs.data.length === 0 ? <Empty>No organizations.</Empty> : (
        <div className="table-scroll"><table className="data-table"><thead><tr><th>Name</th><th>Owner</th><th>Members</th><th>Status</th><th>MFA</th><th>Created</th><th /></tr></thead>
          <tbody>{orgs.data.map((o) => (
            <tr key={o.id}><td>{o.name} <span className="panel-muted panel-mono">{o.slug}</span></td><td>{o.owner_username}</td><td>{o.members}</td><td><Badge value={o.status} /></td><td>{o.require_mfa ? 'required' : '—'}</td><td>{formatDate(o.created_at)}</td>
              <td>{o.status === 'active' ? (
                <button type="button" className="button-secondary panel-button-sm" onClick={() => confirm({ title: `Suspend ${o.name}?`, body: 'All member access to the organization stops; data is retained.', confirmLabel: 'Suspend', danger: true, onConfirm: async () => { await saOrgAction(r, o.id, 'suspend'); await orgs.reload(); } })}>Suspend</button>
              ) : o.status === 'suspended' ? (
                <button type="button" className="button-secondary panel-button-sm" onClick={() => confirm({ title: `Reinstate ${o.name}?`, body: 'Members regain access.', confirmLabel: 'Reinstate', onConfirm: async () => { await saOrgAction(r, o.id, 'reinstate'); await orgs.reload(); } })}>Reinstate</button>
              ) : null}</td></tr>
          ))}</tbody></table></div>
      )}
      <p className="panel-muted">Memberships, policies and SSO are managed by each organization’s owners; every change appears in the audit log.</p>
    </Card>
  );
}

export function SaJobs({ confirm }: { confirm: (r: ConfirmRequest) => void }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [status, setStatus] = useState('failed');
  const [execStatus, setExecStatus] = useState('failed');
  const [error, setError] = useState<string | null>(null);
  const jobs = useLoader((req) => saJobs(req, { status }), [status], 15000);
  const execs = useLoader((req) => saExecutions(req, execStatus || undefined), [execStatus], 15000);
  const act = (id: number, action: 'retry' | 'cancel') => confirm({
    title: `${action === 'retry' ? 'Retry' : 'Cancel'} job #${id}?`,
    body: action === 'retry' ? 'The job is re-queued with a fresh dispatch record and its retry budget reset.' : 'The job stops at its next checkpoint and is marked cancelled.',
    confirmLabel: action === 'retry' ? 'Retry' : 'Cancel job', danger: action === 'cancel',
    onConfirm: async () => { setError(null); try { await saJobAction(r, id, action); await jobs.reload(); } catch (e) { setError(e instanceof Error ? e.message : 'Failed'); } },
  });
  return (
    <>
      <Card title="Background jobs" actions={<select className="field-control" value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Job status"><option value="">All</option>{['queued', 'running', 'completed', 'failed', 'cancelled'].map((s) => <option key={s} value={s}>{s}</option>)}</select>}>
        <ErrorNote message={error ?? jobs.error} />
        {!jobs.data ? <Loading /> : jobs.data.length === 0 ? <Empty>No jobs with this status.</Empty> : (
          <div className="table-scroll"><table className="data-table"><thead><tr><th>ID</th><th>Type</th><th>Status</th><th>User</th><th>Attempts</th><th>Error</th><th>Created</th><th /></tr></thead>
            <tbody>{jobs.data.map((j) => (
              <tr key={j.id}><td>{j.id}</td><td className="panel-mono">{j.job_type}</td><td><Badge value={j.status} /></td><td>{j.user_id ?? '—'}</td><td>{j.attempts}</td><td className="panel-muted">{j.error ?? '—'}</td><td>{formatDate(j.created_at)}</td>
                <td className="panel-row">{['failed', 'cancelled'].includes(j.status) ? <button type="button" className="button-secondary panel-button-sm" onClick={() => act(j.id, 'retry')}>Retry</button> : null}{['queued', 'running'].includes(j.status) ? <button type="button" className="button-secondary panel-button-sm" onClick={() => act(j.id, 'cancel')}>Cancel</button> : null}</td></tr>
            ))}</tbody></table></div>
        )}
      </Card>
      <Card title="Agent executions" actions={<select className="field-control" value={execStatus} onChange={(e) => setExecStatus(e.target.value)} aria-label="Execution status"><option value="">All</option>{['queued', 'running', 'completed', 'failed', 'cancelled'].map((s) => <option key={s} value={s}>{s}</option>)}</select>}>
        <ErrorNote message={execs.error} />
        {!execs.data ? <Loading /> : execs.data.length === 0 ? <Empty>No executions with this status.</Empty> : (
          <div className="table-scroll"><table className="data-table"><thead><tr><th>Execution</th><th>User</th><th>Status</th><th>Agent</th><th>Model</th><th>Recoveries</th><th>Created</th></tr></thead>
            <tbody>{execs.data.map((e) => <tr key={e.id}><td className="panel-mono">{String(e.id).slice(0, 8)}</td><td>{e.user_id}</td><td><Badge value={e.status} /></td><td>{e.agent ?? '—'}</td><td className="panel-mono">{e.model ?? '—'}</td><td>{e.recovery_count}</td><td>{formatDate(e.created_at)}</td></tr>)}</tbody></table></div>
        )}
        <p className="panel-muted">Execution content stays private; this view shows metadata only.</p>
      </Card>
    </>
  );
}

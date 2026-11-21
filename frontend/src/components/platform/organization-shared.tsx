'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Card, Empty, ErrorNote, formatDate, Loading, tabListKeys } from '@/components/ui/panel';
import { listEntities } from '@/lib/api/memory';
import { listMyAgents, listWorkflows } from '@/lib/api/platform';
import {
  can, cloneSharedWorkflow, listMyGoals, listShared, shareResource, unshareResource, type Organization, type ShareType,
} from '@/lib/api/organizations';
import { useAction, useLoader } from '@/lib/use-loader';

const KINDS: Array<{ type: ShareType; label: string; developer: boolean }> = [
  { type: 'agent', label: 'Agents', developer: true },
  { type: 'workflow', label: 'Workflows', developer: true },
  { type: 'goal', label: 'Goals', developer: false },
  { type: 'knowledge', label: 'Team knowledge', developer: false },
];

/** Team library: what members have shared with the organization, and sharing your own agents/workflows. */
export function OrganizationShared({ org, userId }: { org: Organization; userId: number | null }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [kind, setKind] = useState<ShareType>('agent');
  const [pick, setPick] = useState('');
  const [notice, setNotice] = useState<string | null>(null);
  const shared = useLoader((req) => listShared(req, org.id, kind), [org.id, kind]);
  const mineAgents = useLoader((req) => (kind === 'agent' ? listMyAgents(req) : Promise.resolve([])), [kind]);
  const mineWorkflows = useLoader((req) => (kind === 'workflow' ? listWorkflows(req) : Promise.resolve([])), [kind]);
  const mineGoals = useLoader((req) => (kind === 'goal' ? listMyGoals(req) : Promise.resolve([])), [kind]);
  const mineKnowledge = useLoader((req) => (kind === 'knowledge' ? listEntities(req) : Promise.resolve([])), [kind]);
  const { busy, act } = useAction(setError);
  const mine: Array<{ id: number; name: string }> =
    kind === 'agent' ? (mineAgents.data ?? [])
      : kind === 'workflow' ? (mineWorkflows.data ?? [])
        : kind === 'goal' ? (mineGoals.data ?? []).map((g) => ({ id: g.id, name: g.title }))
          : (mineKnowledge.data ?? []).map((e) => ({ id: e.id, name: e.name }));
  const noun = { agent: 'agent', workflow: 'workflow', goal: 'goal', knowledge: 'knowledge entity' }[kind];
  const canShare = can(org, 'org:resources:share') && (kind === 'agent' || kind === 'workflow' ? can(org, 'org:developer:tools') : true);
  const sharedIds = new Set((shared.data ?? []).map((s) => s.resource_id));

  return (
    <div className="panel-stack">
      <div role="tablist" onKeyDown={tabListKeys} aria-label="Shared resource types" className="panel-row">
        {KINDS.map((k) => (
          <button key={k.type} type="button" role="tab" aria-selected={kind === k.type}
            className={kind === k.type ? 'button-primary panel-button-sm' : 'button-secondary panel-button-sm'}
            onClick={() => { setKind(k.type); setPick(''); setNotice(null); }}>{k.label}</button>
        ))}
      </div>
      <ErrorNote message={error ?? shared.error ?? mineGoals.error ?? mineKnowledge.error} />
      {notice ? <div className="panel-card" role="status">{notice}</div> : null}
      <Card title={`Share one of your ${noun === 'knowledge entity' ? 'knowledge entities' : `${noun}s`}`}>
        {!canShare ? <p className="panel-muted">Your role cannot share {kind === 'agent' || kind === 'workflow' ? `${kind}s (developer role required)` : 'resources'}.</p> : (
          <div className="panel-row">
            <label className="auth-label" htmlFor="share-pick">{noun}</label>
            <select id="share-pick" className="field-control" style={{ width: '16rem' }} value={pick} onChange={(e) => setPick(e.target.value)}>
              <option value="">Choose…</option>
              {mine.filter((m) => !sharedIds.has(m.id)).map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
            </select>
            <button type="button" className="button-primary panel-button-sm" disabled={busy || !pick}
              onClick={() => void act(() => shareResource(r, org.id, kind, Number(pick))).then(() => { setPick(''); return shared.reload(); })}>Share with organization</button>
          </div>
        )}
        <p className="panel-muted">
          {kind === 'agent' ? 'Members can run shared agents from chat; they never see the agent’s system prompt. They run with each member’s own tool permissions and quotas.'
            : kind === 'workflow' ? 'Members can copy a shared workflow into their own account. The copy has no schedule or webhook and runs under the copier’s identity.'
              : 'Members see the title and a short description, read-only. Sharing ends immediately when you unshare it or leave the organization.'}
        </p>
      </Card>
      <Card title={`Shared ${KINDS.find((k) => k.type === kind)?.label.toLowerCase()}`}>
        {shared.loading && !shared.data ? <Loading /> : null}
        {shared.data && shared.data.length === 0 ? <Empty>Nothing shared yet.</Empty> : null}
        {shared.data && shared.data.length > 0 ? (
          <div className="table-scroll"><table className="data-table">
            <thead><tr><th>Name</th><th>Description</th><th>Shared</th><th /></tr></thead>
            <tbody>
              {shared.data.map((s) => (
                <tr key={`${s.resource_type}-${s.resource_id}`}>
                  <td>{s.name}</td><td>{s.description ?? '—'}</td><td>{formatDate(s.shared_at)}</td>
                  <td className="panel-row">
                    {kind === 'workflow' && can(org, 'org:developer:tools') ? (
                      <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                        onClick={() => void act(async () => { const copy = await cloneSharedWorkflow(r, org.id, s.resource_id); setNotice(`Copied as “${copy.name}” into your workflows.`); })}>Copy to my workflows</button>
                    ) : null}
                    {(s.shared_by === userId || can(org, 'org:resources:manage')) ? (
                      <button type="button" className="button-secondary panel-button-sm" disabled={busy}
                        onClick={() => void act(() => unshareResource(r, org.id, kind, s.resource_id)).then(() => shared.reload())}>Unshare</button>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table></div>
        ) : null}
      </Card>
    </div>
  );
}

'use client';

import { useState, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import type { ApprovalItem } from '@/types/platform';
import { Badge, Card, Empty, ErrorNote, Loading, PanelPage, formatDate } from '@/components/ui/panel';
import { decideApproval, listApprovals } from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';
import { approvals, common } from '@/lib/i18n';

type ApprovalFilter = 'pending' | 'approved' | 'rejected' | 'expired' | 'all';

const FILTERS = approvals.filters as ReadonlyArray<{ value: ApprovalFilter; label: string }>;

function ApprovalCard({ approval, onChanged }: { approval: ApprovalItem; onChanged: () => Promise<void> }): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [reason, setReason] = useState('');
  const [error, setError] = useState<string | null>(null);
  const { busy, act } = useAction(setError);

  const decide = async (decision: 'approve' | 'reject') => {
    if (busy) return;
    setError(null);
    const trimmed = reason.trim();
    if (await act(() => decideApproval(r, approval.id, decision, trimmed || undefined))) {
      setReason('');
      await onChanged();
    }
  };

  return (
    <Card title={`${approval.tool_id} · #${approval.id}`}>
      <div className="panel-row" style={{ gap: '0.5rem', flexWrap: 'wrap', alignItems: 'center' }}>
        <Badge value={approval.status} />
        <span className="panel-muted">{approvals.risk(approval.risk_level)}</span>
        {approval.execution_id ? <span className="panel-muted">{approvals.execution(approval.execution_id)}</span> : null}
        {approval.workflow_run_id ? <span className="panel-muted">{approvals.workflowRun(approval.workflow_run_id)}</span> : null}
        <span className="panel-muted">{approvals.created(formatDate(approval.created_at))}</span>
        <span className="panel-muted">{approvals.expires(formatDate(approval.expires_at))}</span>
        {approval.decided_at ? <span className="panel-muted">{approvals.decided(formatDate(approval.decided_at))}</span> : null}
      </div>
      {approval.reason ? <p className="panel-muted">{approvals.reason(approval.reason)}</p> : null}
      <pre className="panel-pre">{JSON.stringify(approval.arguments, null, 2)}</pre>
      <ErrorNote message={error} />
      {approval.status === 'pending' ? (
        <>
          <label className="sa-field-label" htmlFor={`approval-reason-${approval.id}`}>{approvals.reasonLabel}</label>
          <input
            id={`approval-reason-${approval.id}`}
            className="sa-field-control"
            value={reason}
            maxLength={500}
            disabled={busy}
            onChange={(e) => setReason(e.target.value)}
            placeholder={approvals.reasonPlaceholder}
          />
          <div className="approval-actions" style={{ marginTop: '0.5rem' }}>
            <button type="button" className="button-primary panel-button-sm" disabled={busy} onClick={() => void decide('approve')}>{approvals.approve}</button>
            <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void decide('reject')}>{approvals.reject}</button>
          </div>
        </>
      ) : null}
    </Card>
  );
}

export function ApprovalsPanel(): ReactElement {
  const [filter, setFilter] = useState<ApprovalFilter>('pending');
  const list = useLoader(
    (r) => listApprovals(r, filter === 'all' ? undefined : filter),
    [filter],
    filter === 'pending' ? 5000 : undefined,
  );

  const emptyMessage = filter === 'pending' ? approvals.emptyPending : approvals.emptyFiltered;

  return (
    <PanelPage
      title={approvals.title}
      description={approvals.description}
      actions={
        <div className="panel-row" style={{ gap: '0.5rem', alignItems: 'center' }}>
          <label className="panel-muted" htmlFor="approval-filter">{approvals.filterLabel}</label>
          <select
            id="approval-filter"
            className="field-control"
            value={filter}
            onChange={(e) => setFilter(e.target.value as ApprovalFilter)}
          >
            {FILTERS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
          </select>
          <button type="button" className="button-secondary panel-button-sm" onClick={() => void list.reload()}>
            {common.refresh}
          </button>
        </div>
      }
    >
      <ErrorNote message={list.error} />
      {list.loading && !list.data ? <Loading what={approvals.loading} /> : null}
      {list.data && list.data.length === 0 ? <Empty>{emptyMessage}</Empty> : null}
      {list.data && list.data.length > 0 ? (
        <div className="panel-stack">
          {list.data.map((approval) => (
            <ApprovalCard key={approval.id} approval={approval} onChanged={list.reload} />
          ))}
        </div>
      ) : null}
    </PanelPage>
  );
}

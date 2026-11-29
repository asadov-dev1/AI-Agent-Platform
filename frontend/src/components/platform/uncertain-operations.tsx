'use client';

import { useState, useSyncExternalStore, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { Badge, Card, Empty, ErrorNote, Loading, PanelPage, formatDate } from '@/components/ui/panel';
import {
  getToolOperation,
  listToolOperations,
  newDecisionKey,
  reconcileToolOperation,
  resolveToolOperation,
} from '@/lib/api/tool-operations';
import { useAction, useLoader } from '@/lib/use-loader';
import type { ResolveOutcome, ToolOperation, ToolOperationDecision, ToolOperationDetail } from '@/types/tool-operations';

/** How a settled operation's outcome was established, in words the owner reads. */
export function resolutionLabel(op: Pick<ToolOperation, 'status' | 'resolution' | 'resolution_kind'>): string {
  if (op.status === 'uncertain') return 'Outcome unknown';
  if (op.resolution_kind === 'verified') {
    return op.resolution === 'reconciled' ? 'Verified: took effect' : 'Verified: did not take effect';
  }
  if (op.resolution_kind === 'owner_confirmed') {
    return op.resolution === 'user_confirmed_completed' ? 'Confirmed by you: took effect' : 'Confirmed by you: did not take effect';
  }
  return op.status;
}

export function decisionLabel(d: Pick<ToolOperationDecision, 'actor' | 'outcome' | 'verified'>): string {
  const what = { applied: 'took effect', not_applied: 'did not take effect', unresolved: 'still unknown' }[d.outcome];
  if (d.actor === 'reconciliation') return d.verified ? `Verified by checking the external system: ${what}` : `Checked the external system: ${what}`;
  return `You recorded: ${what}`;
}

export function scopeLabel(op: Pick<ToolOperation, 'workflow_run_id' | 'execution_id' | 'step_key'>): string {
  return op.workflow_run_id !== null ? `Goal/workflow run #${op.workflow_run_id}, step “${op.step_key}”` : `Chat execution #${op.execution_id ?? '?'}`;
}

const FINAL: Record<Exclude<ResolveOutcome, 'unresolved'>, string> = {
  confirmed_applied: 'It took effect',
  confirmed_not_applied: 'It did not take effect',
};

function Evidence({ op }: { op: ToolOperationDetail }): ReactElement {
  return (
    <div className="panel-stack">
      <h3 className="panel-card-title">Evidence</h3>
      <dl className="panel-stack">
        <div><dt className="panel-muted">Why it is uncertain</dt><dd>{op.error ?? '—'}</dd></div>
        <div><dt className="panel-muted">Arguments (redacted)</dt><dd><pre className="panel-pre">{JSON.stringify(op.summary, null, 2)}</pre></dd></div>
        <div>
          <dt className="panel-muted">Reference recorded by the tool</dt>
          <dd>{op.reference ? <pre className="panel-pre">{JSON.stringify(op.reference, null, 2)}</pre> : 'None: the call was interrupted before it recorded one.'}</dd>
        </div>
      </dl>
      <h3 className="panel-card-title">Decision history</h3>
      {op.decisions.length === 0 ? <Empty>No decisions yet.</Empty> : (
        <ol className="panel-stack" aria-label="Decision history">
          {op.decisions.map((d) => (
            <li key={d.id} className="panel-card">
              <div className="panel-row">
                <Badge value={d.verified ? 'verified' : d.actor === 'owner' && d.outcome !== 'unresolved' ? 'confirmed by you' : 'unresolved'} />
                <span>{decisionLabel(d)}</span>
                <span className="panel-muted">{formatDate(d.created_at)} · attempt {d.episode}</span>
              </div>
              {d.note ? <span className="panel-muted">Note: {d.note}</span> : null}
              {typeof d.evidence.reason === 'string' ? <span className="panel-muted">{d.evidence.reason}</span> : null}
              {typeof d.evidence.detail === 'string' ? <span className="panel-muted">{d.evidence.detail}</span> : null}
              {typeof d.evidence.result_excerpt === 'string' ? <pre className="panel-pre">{d.evidence.result_excerpt}</pre> : null}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

export function OperationDetail({ id, onChanged }: { id: number; onChanged: () => void }): ReactElement {
  const { requestAuthenticated } = useAuth();
  const detail = useLoader((r) => getToolOperation(r, id), [id]);
  const [error, setError] = useState<string | null>(null);
  const { busy, act } = useAction(setError);
  const [confirming, setConfirming] = useState<Exclude<ResolveOutcome, 'unresolved'> | null>(null);
  const [note, setNote] = useState('');
  // One key per decision the owner is making, so a retried click is answered
  // with the first result; a new key after each recorded decision.
  const [decisionKey, setDecisionKey] = useState(newDecisionKey);

  const run = async (call: () => Promise<ToolOperationDetail>) => {
    setError(null);
    if (await act(call)) {
      setConfirming(null);
      setNote('');
      setDecisionKey(newDecisionKey());
      await detail.reload();
      onChanged();
    }
  };

  const op = detail.data;
  if (detail.loading && !op) return <Loading />;
  if (!op) return <ErrorNote message={detail.error} />;
  const open = op.status === 'uncertain';
  return (
    <div className="panel-stack" aria-label={`Operation ${op.id}`}>
      <div className="panel-row">
        <strong>{op.tool_id}</strong>
        <Badge value={op.resolution_kind === 'verified' ? 'verified' : op.status} />
        <span>{resolutionLabel(op)}</span>
      </div>
      <span className="panel-muted">{scopeLabel(op)} · started {formatDate(op.started_at ?? op.created_at)} · uncertain since {formatDate(op.uncertain_at)}</span>
      <ErrorNote message={error ?? detail.error} />
      <Evidence op={op} />
      {open ? (
        <div className="panel-stack">
          <h3 className="panel-card-title">Resolve</h3>
          <p className="panel-muted">
            This action is not repeated automatically. Check the external system first if you can; a decision that it took effect or
            did not is final and cannot be changed.
          </p>
          {op.reconcilable ? (
            <button type="button" className="button-primary panel-button-sm" disabled={busy}
              onClick={() => void run(() => reconcileToolOperation(requestAuthenticated, op.id, decisionKey))}>
              Check the external system
            </button>
          ) : <span className="panel-muted">This tool cannot check the external system; only you can confirm the outcome.</span>}
          <label className="field-label" htmlFor={`op-note-${op.id}`}>Note (optional)</label>
          <textarea id={`op-note-${op.id}`} className="field-control" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
          {confirming ? (
            <div role="alertdialog" aria-labelledby={`op-confirm-${op.id}`} className="panel-card">
              <p id={`op-confirm-${op.id}`}><strong>Record “{FINAL[confirming]}”?</strong> This is final and cannot be undone.</p>
              <div className="approval-actions">
                <button type="button" className="button-primary panel-button-sm" disabled={busy}
                  onClick={() => void run(() => resolveToolOperation(requestAuthenticated, op.id, confirming, decisionKey, note.trim() || undefined))}>
                  Confirm
                </button>
                <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => setConfirming(null)}>Cancel</button>
              </div>
            </div>
          ) : (
            <div className="approval-actions">
              <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => setConfirming('confirmed_applied')}>It took effect</button>
              <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => setConfirming('confirmed_not_applied')}>It did not take effect</button>
              <button type="button" className="button-quiet panel-button-sm" disabled={busy}
                onClick={() => void run(() => resolveToolOperation(requestAuthenticated, op.id, 'unresolved', decisionKey, note.trim() || undefined))}>
                Still unknown
              </button>
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}

function OperationList({ items, selected, onSelect, label }: {
  items: ToolOperation[]; selected: number | null; onSelect: (id: number) => void; label: string;
}): ReactElement {
  return (
    <ul className="panel-stack" aria-label={label}>
      {items.map((op) => (
        <li key={op.id}>
          <button type="button" className={selected === op.id ? 'button-primary panel-button-sm' : 'button-secondary panel-button-sm'}
            aria-pressed={selected === op.id} onClick={() => onSelect(op.id)}>
            #{op.id} {op.tool_id} · {resolutionLabel(op)} · {formatDate(op.uncertain_at ?? op.created_at)}
          </button>
        </li>
      ))}
    </ul>
  );
}

function subscribeHash(onChange: () => void): () => void {
  window.addEventListener('hashchange', onChange);
  return () => window.removeEventListener('hashchange', onChange);
}

export function UncertainOperationsPanel(): ReactElement {
  const operations = useLoader((r) => listToolOperations(r), [], 15000);
  const [picked, setSelected] = useState<number | null>(null);
  // Deep link from a notification: /operations#op-<id>. The server snapshot
  // is empty, so server and hydrated client markup match.
  const hash = useSyncExternalStore(subscribeHash, () => window.location.hash, () => '');
  const linked = /^#op-(\d+)$/.exec(hash);
  const selected = picked ?? (linked ? Number(linked[1]) : null);
  const all = operations.data ?? [];
  const uncertain = all.filter((o) => o.status === 'uncertain');
  const settled = all.filter((o) => o.resolution_kind !== null);
  const current = selected ?? uncertain[0]?.id ?? null;
  return (
    <PanelPage
      title="Uncertain actions"
      description="Side-effecting actions whose outcome the platform could not establish after an interruption. They are never repeated automatically: check the external system, or record what happened."
    >
      <ErrorNote message={operations.error} />
      <Card title="Needs your check">
        {operations.loading && !operations.data ? <Loading /> : null}
        {operations.data && uncertain.length === 0 ? <Empty>No actions with an uncertain outcome.</Empty> : null}
        {uncertain.length ? <OperationList items={uncertain} selected={current} onSelect={setSelected} label="Uncertain actions" /> : null}
      </Card>
      {current !== null ? (
        <Card title={`Action #${current}`}>
          <OperationDetail key={current} id={current} onChanged={() => void operations.reload()} />
        </Card>
      ) : null}
      <Card title="Settled">
        {operations.data && settled.length === 0 ? <Empty>Nothing settled yet.</Empty> : null}
        {settled.length ? <OperationList items={settled} selected={current} onSelect={setSelected} label="Settled actions" /> : null}
      </Card>
    </PanelPage>
  );
}

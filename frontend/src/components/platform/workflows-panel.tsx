'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import {
  cancelWorkflowRun, createWorkflow, deleteWorkflow, listWorkflowRuns, listWorkflows, retryWorkflowRun, runWorkflow, updateWorkflow,
} from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';
import type { WorkflowRun, WorkflowStepDef } from '@/types/platform';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading, PanelPage } from '@/components/ui/panel';

const EXAMPLE = JSON.stringify(
  {
    steps: [
      { id: 'research', agent_id: 'research_agent', prompt: 'Research: {{input}}', depends_on: [] },
      { id: 'write', agent_id: 'writer_agent', prompt: 'Write a summary using {{steps.research.output}}', depends_on: ['research'] },
    ],
  },
  null,
  2,
);

function parseSteps(text: string): WorkflowStepDef[] {
  const parsed: unknown = JSON.parse(text);
  if (!parsed || typeof parsed !== 'object' || !Array.isArray((parsed as { steps?: unknown }).steps)) {
    throw new Error('The definition must be an object with a "steps" array.');
  }
  return (parsed as { steps: WorkflowStepDef[] }).steps;
}

function RunView({ run }: { run: WorkflowRun }): ReactElement {
  return (
    <div className="panel-stack">
      <div className="panel-row">
        <strong>Run #{run.id}</strong><Badge value={run.status} />
        <span className="panel-muted">{run.trigger} · {formatDate(run.created_at)} · {run.total_tokens} tokens · ${run.cost_usd}</span>
      </div>
      {run.step_results.map((s) => (
        <div key={s.id} className="panel-row"><Badge value={s.status} /><span>{s.name}</span>{s.latency_ms !== null ? <span className="panel-muted">{s.latency_ms} ms</span> : null}{s.error ? <span className="state-error">{s.error}</span> : null}</div>
      ))}
      {run.error ? <div className="state-error">{run.error}</div> : null}
      {run.output ? <pre className="panel-pre">{run.output}</pre> : null}
    </div>
  );
}

export function WorkflowsPanel(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [definition, setDefinition] = useState(EXAMPLE);
  const [interval, setInterval_] = useState('');
  const [runInput, setRunInput] = useState('');
  const [selected, setSelected] = useState<number | null>(null);
  const { busy, act } = useAction(setError);
  const workflows = useLoader((req) => listWorkflows(req));
  // Live while any run is open.
  const runs = useLoader((req) => listWorkflowRuns(req, selected ?? undefined), [selected], 2500);

  const create = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    let steps: WorkflowStepDef[];
    try { steps = parseSteps(definition); } catch (caught) { setError(caught instanceof Error ? caught.message : 'Invalid JSON.'); return; }
    const minutes = interval.trim() ? Number(interval) : null;
    if (await act(() => createWorkflow(r, {
      name, description: '', definition: { steps }, is_enabled: true,
      schedule_interval_minutes: minutes, schedule_input: null,
    }))) { setName(''); await workflows.reload(); }
  };
  const start = async (id: number) => { if (await act(() => runWorkflow(r, id, runInput))) await runs.reload(); };

  return (
    <PanelPage title="Workflows" description="Chain agents into a pipeline. Steps run in parallel when they do not depend on each other; a workflow can also run on a schedule.">
      <ErrorNote message={error ?? workflows.error ?? runs.error} />
      <Card title="New workflow">
        <form className="panel-stack" onSubmit={(e) => void create(e)}>
          <label className="field-label" htmlFor="wf-name">Name</label>
          <input id="wf-name" className="field-control" required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />
          <label className="field-label" htmlFor="wf-def">Definition (JSON)</label>
          <textarea id="wf-def" className="field-control panel-textarea panel-mono" style={{ minHeight: '11rem' }} value={definition} onChange={(e) => setDefinition(e.target.value)} spellCheck={false} />
          <label className="field-label" htmlFor="wf-interval">Run every N minutes (optional, minimum 5)</label>
          <input id="wf-interval" className="field-control" type="number" min={5} max={43200} value={interval} onChange={(e) => setInterval_(e.target.value)} />
          <button type="submit" className="button-primary panel-button-sm" disabled={busy || !name.trim()}>Create workflow</button>
        </form>
      </Card>

      <Card title="My workflows">
        <label className="field-label" htmlFor="wf-run-input">Input for manual runs</label>
        <input id="wf-run-input" className="field-control" maxLength={8000} value={runInput} onChange={(e) => setRunInput(e.target.value)} />
        {workflows.loading && !workflows.data ? <Loading /> : null}
        {workflows.data && workflows.data.length === 0 ? <Empty>No workflows yet.</Empty> : null}
        {workflows.data?.map((w) => (
          <div key={w.id} className="panel-row">
            <strong>{w.name}</strong>
            <span className="panel-muted">{w.definition.steps.length} steps{w.schedule_interval_minutes ? ` · every ${w.schedule_interval_minutes} min · next ${formatDate(w.next_run_at)}` : ''}</span>
            {!w.is_enabled ? <Badge value="disabled" /> : null}
            <button type="button" className="button-primary panel-button-sm" disabled={busy || !w.is_enabled} onClick={() => void start(w.id)}>Run</button>
            <button type="button" className="button-quiet panel-button-sm" onClick={() => setSelected(selected === w.id ? null : w.id)}>{selected === w.id ? 'All runs' : 'Runs'}</button>
            <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void act(() => updateWorkflow(r, w.id, { is_enabled: !w.is_enabled })).then(() => workflows.reload())}>{w.is_enabled ? 'Disable' : 'Enable'}</button>
            <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => { if (window.confirm(`Delete ${w.name}?`)) void act(() => deleteWorkflow(r, w.id)).then(() => workflows.reload()); }}>Delete</button>
          </div>
        ))}
      </Card>

      <Card title="Runs">
        {runs.data && runs.data.length === 0 ? <Empty>No runs yet.</Empty> : null}
        {runs.data?.map((run) => (
          <div key={run.id} className="panel-stack">
            <RunView run={run} />
            {run.status === 'queued' || run.status === 'running'
              ? <div><button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => cancelWorkflowRun(r, run.id)).then(() => runs.reload())}>Cancel run</button></div>
              : null}
            {run.status === 'failed'
              ? <div><button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => retryWorkflowRun(r, run.id)).then(() => runs.reload())}>Retry (keeps finished steps)</button></div>
              : null}
          </div>
        ))}
      </Card>
    </PanelPage>
  );
}

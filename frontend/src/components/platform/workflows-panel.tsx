'use client';

import { useEffect, useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { getAgents } from '@/lib/api/catalog';
import {
  cancelWorkflowRun, createWorkflow, deleteWorkflow, duplicateWorkflow, emitWorkflowEvent, instantiateWorkflowTemplate,
  listWorkflowRuns, listWorkflowTemplates, listWorkflows, pauseWorkflowRun, resumeWorkflowRun, retryWorkflowRun,
  revokeWorkflowWebhook, rotateWorkflowWebhook, runWorkflow, updateWorkflow,
} from '@/lib/api/platform';
import { WorkflowEditor, type EditorAgent } from '@/components/platform/workflow-editor';
import { useAction, useLoader } from '@/lib/use-loader';
import type { WorkflowItem, WorkflowRun, WorkflowStepDef } from '@/types/platform';
import { Badge, Card, Empty, ErrorNote, formatDate, Loading, PanelPage } from '@/components/ui/panel';

function RunView({ run, agents }: { run: WorkflowRun; agents: EditorAgent[] }): ReactElement {
  const [showGraph, setShowGraph] = useState(false);
  const awaiting = run.config?.awaiting_approval ?? [];
  return (
    <div className="panel-stack">
      <div className="panel-row">
        <strong>Run #{run.id}</strong><Badge value={run.status} />
        <span className="panel-muted">{run.trigger} · {formatDate(run.created_at)} · {run.total_tokens} tokens · ${run.cost_usd}</span>
      </div>
      {awaiting.length > 0 ? (
        <p className="panel-muted" role="status">
          Waiting for your approval of {awaiting.join(', ')} — decide it under <a href="/approvals">Approvals</a>.
        </p>
      ) : null}
      {run.definition ? (
        <div>
          <button type="button" className="button-quiet panel-button-sm" onClick={() => setShowGraph(!showGraph)}>{showGraph ? 'Hide graph' : 'Show graph & node results'}</button>
          {showGraph ? <WorkflowEditor readOnly steps={run.definition.steps} agents={agents} results={run.step_results} /> : null}
        </div>
      ) : null}
      {run.step_results.map((s) => (
        <div key={s.id} className="panel-row"><Badge value={s.status} /><span>{s.name}</span>{s.approval ? <span className="panel-muted">approval: {s.approval}</span> : null}{s.latency_ms !== null ? <span className="panel-muted">{s.latency_ms} ms</span> : null}{s.skip_reason ? <span className="panel-muted">{s.skip_reason}</span> : null}{s.error ? <span className="state-error">{s.error}</span> : null}</div>
      ))}
      {run.error ? <div className="state-error">{run.error}</div> : null}
      {run.output ? <pre className="panel-pre">{run.output}</pre> : null}
    </div>
  );
}

const BLANK: WorkflowStepDef[] = [
  { id: 'step_1', name: 'Step 1', agent_id: 'general_agent', prompt: '{{input}}', depends_on: [], position: { x: 40, y: 40 } },
];

export function WorkflowsPanel(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [enabled, setEnabled] = useState(true);
  const [steps, setSteps] = useState<WorkflowStepDef[]>(BLANK);
  const [interval, setInterval_] = useState('');
  const [scheduleInput, setScheduleInput] = useState('');
  const [event, setEvent] = useState('');
  const [chainSource, setChainSource] = useState('');
  const [chainOn, setChainOn] = useState<'completed' | 'failed' | 'any'>('completed');
  const [asTemplate, setAsTemplate] = useState(false);
  const [runInput, setRunInput] = useState('');
  const [selected, setSelected] = useState<number | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const [agents, setAgents] = useState<EditorAgent[]>([]);
  const { busy, act } = useAction(setError);
  const workflows = useLoader((req) => listWorkflows(req));
  const templates = useLoader((req) => listWorkflowTemplates(req));
  // Live while any run is open.
  const runs = useLoader((req) => listWorkflowRuns(req, selected ?? undefined), [selected], 2500);

  useEffect(() => {
    let alive = true;
    getAgents(r).then((list) => { if (alive) setAgents(list.map((a) => ({ agent_id: a.agent_id, display_name: a.display_name }))); }).catch(() => undefined);
    return () => { alive = false; };
  }, [r]);

  const reset = () => {
    setEditingId(null); setName(''); setDescription(''); setEnabled(true); setSteps(BLANK);
    setInterval_(''); setScheduleInput(''); setEvent(''); setChainSource(''); setChainOn('completed'); setAsTemplate(false);
  };
  const load = (w: WorkflowItem) => {
    setEditingId(w.id); setName(w.name); setDescription(w.description ?? ''); setEnabled(w.is_enabled);
    setSteps(w.definition.steps); setInterval_(w.schedule_interval_minutes?.toString() ?? '');
    setScheduleInput(w.schedule_input ?? '');
    setEvent(w.trigger_event ?? ''); setChainSource(w.chain_source_id?.toString() ?? ''); setChainOn(w.chain_on ?? 'completed'); setAsTemplate(w.is_template);
    setSecret(null);
  };

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    const body = {
      name, description, definition: { steps }, is_enabled: enabled,
      schedule_interval_minutes: interval.trim() ? Number(interval) : null,
      schedule_input: scheduleInput.trim() ? scheduleInput : null,
      is_template: asTemplate, trigger_event: event.trim() || null,
      chain_source_id: chainSource ? Number(chainSource) : null, chain_on: chainSource ? chainOn : null,
    };
    const ok = await act(() => (editingId ? updateWorkflow(r, editingId, body) : createWorkflow(r, body)));
    if (ok) { reset(); await workflows.reload(); await templates.reload(); }
  };
  const start = async (id: number) => { if (await act(() => runWorkflow(r, id, runInput))) await runs.reload(); };
  const refreshAll = async () => { await workflows.reload(); await templates.reload(); };

  return (
    <PanelPage title="Workflows" description="Build pipelines visually: branches, loops, parallel steps and error handling. Trigger them manually, on a schedule, by webhook, by event, or by chaining workflows.">
      <ErrorNote message={error ?? workflows.error ?? runs.error} />
      <Card title={editingId ? `Editing workflow #${editingId}` : 'New workflow'}>
        <form className="panel-stack" onSubmit={(e) => void save(e)}>
          <label className="field-label" htmlFor="wf-name">Name</label>
          <input id="wf-name" className="field-control" required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />
          <label className="field-label" htmlFor="wf-description">Description</label>
          <input id="wf-description" className="field-control" maxLength={1000} value={description} onChange={(e) => setDescription(e.target.value)} />
          <WorkflowEditor steps={steps} onChange={setSteps} agents={agents} />
          <div className="panel-row">
            <label className="field-label" htmlFor="wf-interval">Every N min</label>
            <input id="wf-interval" className="field-control" style={{ width: '7rem' }} type="number" min={5} max={43200} value={interval} onChange={(e) => setInterval_(e.target.value)} />
            <label className="field-label" htmlFor="wf-event">On event</label>
            <input id="wf-event" className="field-control" style={{ width: '12rem' }} placeholder="e.g. order.created" maxLength={64} value={event} onChange={(e) => setEvent(e.target.value)} />
          </div>
          <label className="field-label" htmlFor="wf-schedule-input">Input for scheduled runs (optional)</label>
          <input id="wf-schedule-input" className="field-control" maxLength={8000} value={scheduleInput} onChange={(e) => setScheduleInput(e.target.value)} />
          <div className="panel-row">
            <label className="field-label" htmlFor="wf-chain">Start after workflow</label>
            <select id="wf-chain" className="field-control" style={{ width: 'auto' }} value={chainSource} onChange={(e) => setChainSource(e.target.value)}>
              <option value="">(none)</option>
              {workflows.data?.filter((w) => w.id !== editingId && !w.is_template).map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
            </select>
            {chainSource ? (
              <select aria-label="Chain when" className="field-control" style={{ width: 'auto' }} value={chainOn} onChange={(e) => setChainOn(e.target.value as 'completed' | 'failed' | 'any')}>
                <option value="completed">when it completes</option><option value="failed">when it fails</option><option value="any">either way</option>
              </select>
            ) : null}
            <label className="panel-row"><input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> Workflow enabled</label>
            <label className="panel-row"><input type="checkbox" checked={asTemplate} onChange={(e) => setAsTemplate(e.target.checked)} /> Save as reusable template</label>
          </div>
          <div className="panel-row">
            <button type="submit" className="button-primary panel-button-sm" disabled={busy || !name.trim()}>{editingId ? 'Save changes' : 'Create workflow'}</button>
            {editingId ? <button type="button" className="button-quiet panel-button-sm" onClick={reset}>Cancel edit</button> : null}
          </div>
        </form>
      </Card>

      <Card title="Templates">
        {templates.data?.map((tpl) => (
          <div key={tpl.key} className="panel-row">
            <strong>{tpl.name}</strong><span className="panel-muted">{tpl.description} · {tpl.definition.steps.length} steps</span>
            {tpl.builtin ? <Badge value="built-in" /> : null}
            <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => instantiateWorkflowTemplate(r, tpl.key)).then(refreshAll)}>Use template</button>
          </div>
        ))}
      </Card>

      <Card title="My workflows">
        <label className="field-label" htmlFor="wf-run-input">Input for manual runs / events</label>
        <input id="wf-run-input" className="field-control" maxLength={8000} value={runInput} onChange={(e) => setRunInput(e.target.value)} />
        {workflows.loading && !workflows.data ? <Loading /> : null}
        {workflows.data && workflows.data.length === 0 ? <Empty>No workflows yet.</Empty> : null}
        {workflows.data?.map((w) => (
          <div key={w.id} className="panel-stack">
            <div className="panel-row">
              <strong>{w.name}</strong>
              <span className="panel-muted">
                {w.definition.steps.length} steps
                {w.schedule_interval_minutes ? ` · every ${w.schedule_interval_minutes} min · next ${formatDate(w.next_run_at)}` : ''}
                {w.trigger_event ? ` · on “${w.trigger_event}”` : ''}
                {w.chain_source_id ? ` · after #${w.chain_source_id} (${w.chain_on})` : ''}
                {w.has_webhook ? ' · webhook' : ''}
              </span>
              {w.is_template ? <Badge value="template" /> : null}
              {!w.is_enabled ? <Badge value="disabled" /> : null}
              <button type="button" className="button-primary panel-button-sm" disabled={busy || !w.is_enabled || w.is_template} onClick={() => void start(w.id)}>Run</button>
              <button type="button" className="button-quiet panel-button-sm" onClick={() => load(w)}>Edit</button>
              <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void act(() => duplicateWorkflow(r, w.id)).then(refreshAll)}>Duplicate</button>
              <button type="button" className="button-quiet panel-button-sm" onClick={() => setSelected(selected === w.id ? null : w.id)}>{selected === w.id ? 'All runs' : 'Runs'}</button>
              <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void act(() => updateWorkflow(r, w.id, { is_enabled: !w.is_enabled })).then(refreshAll)}>{w.is_enabled ? 'Disable' : 'Enable'}</button>
              <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => { if (window.confirm(`Delete ${w.name}?`)) void act(() => deleteWorkflow(r, w.id)).then(refreshAll); }}>Delete</button>
            </div>
            {!w.is_template ? (
              <div className="panel-row">
                <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void act(async () => { const res = await rotateWorkflowWebhook(r, w.id); setSecret(`${w.id}|${res.url_path}`); }).then(refreshAll)}>{w.has_webhook ? 'Rotate webhook' : 'Create webhook'}</button>
                {w.has_webhook ? <button type="button" className="button-quiet panel-button-sm" disabled={busy} onClick={() => void act(() => revokeWorkflowWebhook(r, w.id)).then(refreshAll)}>Revoke webhook</button> : null}
                {secret?.startsWith(`${w.id}|`) ? <code className="panel-mono">POST &lt;API host&gt;{secret.slice(secret.indexOf('|') + 1)} {'{"input": "..."}'} — shown once, copy it now</code> : null}
              </div>
            ) : null}
          </div>
        ))}
        {event.trim() ? (
          <div><button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => emitWorkflowEvent(r, event.trim(), runInput)).then(() => runs.reload())}>Emit event “{event.trim()}” now</button></div>
        ) : null}
      </Card>

      <Card title="Runs">
        {runs.data && runs.data.length === 0 ? <Empty>No runs yet.</Empty> : null}
        {runs.data?.map((run) => (
          <div key={run.id} className="panel-stack">
            <RunView run={run} agents={agents} />
            <div className="panel-row">
              {run.status === 'queued' || run.status === 'running'
                ? <button type="button" className="button-secondary panel-button-sm" disabled={busy || run.pause_requested} onClick={() => void act(() => pauseWorkflowRun(r, run.id)).then(() => runs.reload())}>{run.pause_requested ? 'Pausing…' : 'Pause'}</button>
                : null}
              {run.status === 'paused' && (run.config?.awaiting_approval?.length ?? 0) === 0
                ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => resumeWorkflowRun(r, run.id)).then(() => runs.reload())}>Resume</button>
                : null}
              {run.status === 'queued' || run.status === 'running' || run.status === 'paused'
                ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => cancelWorkflowRun(r, run.id)).then(() => runs.reload())}>Cancel run</button>
                : null}
              {run.status === 'failed'
                ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => retryWorkflowRun(r, run.id)).then(() => runs.reload())}>Retry (keeps finished steps)</button>
                : null}
            </div>
          </div>
        ))}
      </Card>
    </PanelPage>
  );
}

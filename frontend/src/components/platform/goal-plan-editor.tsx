'use client';

import { useMemo, useState, type ReactElement } from 'react';

import type { AgentCatalogEntry } from '@/types/api';
import type { WorkflowStepDef } from '@/types/platform';
import { nextStepId, planWaves, removeStep, validatePlan } from '@/lib/goal-plan';

interface Props {
  runId: number;
  initial: WorkflowStepDef[];
  agents: AgentCatalogEntry[];
  maxRevisions: number;
  busy: boolean;
  approvalExpired?: boolean;
  onSave: (steps: WorkflowStepDef[]) => Promise<boolean>;
  onApprove: () => Promise<unknown>;
  onReject: (reason: string) => Promise<unknown>;
}

const clone = (steps: WorkflowStepDef[]): WorkflowStepDef[] => steps.map((s) => ({ ...s, depends_on: [...s.depends_on], review: s.review ? { ...s.review } : null }));

/** Review, edit, approve or reject the generated plan of a goal run. */
export function GoalPlanEditor({ runId, initial, agents, maxRevisions, busy, approvalExpired, onSave, onApprove, onReject }: Props): ReactElement {
  const [steps, setSteps] = useState<WorkflowStepDef[]>(() => clone(initial));
  const [reason, setReason] = useState('');
  const dirty = useMemo(() => JSON.stringify(steps) !== JSON.stringify(initial), [steps, initial]);
  const problem = useMemo(() => validatePlan(steps), [steps]);
  const waves = useMemo(() => planWaves(steps), [steps]);
  const agentName = (id: string) => agents.find((a) => a.agent_id === id)?.display_name ?? id;

  const patch = (id: string, change: Partial<WorkflowStepDef>) =>
    setSteps((current) => current.map((s) => (s.id === id ? { ...s, ...change } : s)));
  const toggleDependency = (id: string, dep: string, on: boolean) =>
    setSteps((current) => current.map((s) => (s.id !== id ? s : {
      ...s,
      depends_on: on ? [...s.depends_on, dep] : s.depends_on.filter((d) => d !== dep),
    })));
  const add = () => setSteps((current) => [...current, {
    id: nextStepId(current.map((s) => s.id), 'new step'),
    name: 'New step',
    agent_id: agents[0]?.agent_id ?? 'general_agent',
    prompt: '',
    depends_on: [],
    review: null,
  }]);

  return (
    <div className="panel-stack" role="group" aria-label={`Plan editor for goal run ${runId}`}>
      <p className="panel-muted">
        Review the plan before anything runs. Steps in the same stage run in parallel; a step waits for the steps it depends on.
        Approval applies to the saved plan — save your edits first.
      </p>
      <ol className="panel-muted" aria-label="Execution stages">
        {waves.map((wave, index) => <li key={wave.join(',')}>Stage {index + 1}: {wave.join(', ')}</li>)}
      </ol>
      {steps.map((step, index) => {
        const others = steps.filter((s) => s.id !== step.id);
        const prefix = `plan-${runId}-${step.id}`;
        return (
          <fieldset key={step.id} className="panel-stack panel-card">
            <legend>Step {index + 1}: {step.id}</legend>
            <label className="field-label" htmlFor={`${prefix}-name`}>Title</label>
            <input id={`${prefix}-name`} className="field-control" maxLength={120} value={step.name ?? ''} onChange={(e) => patch(step.id, { name: e.target.value })} />
            <label className="field-label" htmlFor={`${prefix}-agent`}>Agent</label>
            <select id={`${prefix}-agent`} className="field-control" value={step.agent_id} onChange={(e) => patch(step.id, { agent_id: e.target.value })}>
              {!agents.some((a) => a.agent_id === step.agent_id) ? <option value={step.agent_id}>{step.agent_id}</option> : null}
              {agents.map((a) => <option key={a.agent_id} value={a.agent_id}>{a.display_name}</option>)}
            </select>
            <label className="field-label" htmlFor={`${prefix}-prompt`}>Instructions</label>
            <textarea id={`${prefix}-prompt`} className="field-control panel-textarea" maxLength={4000} value={step.prompt} onChange={(e) => patch(step.id, { prompt: e.target.value })} />
            {others.length > 0 ? (
              <fieldset className="panel-row">
                <legend className="field-label">Waits for</legend>
                {others.map((o) => (
                  <label key={o.id} className="panel-row">
                    <input type="checkbox" checked={step.depends_on.includes(o.id)} onChange={(e) => toggleDependency(step.id, o.id, e.target.checked)} />
                    {o.name || o.id}
                  </label>
                ))}
              </fieldset>
            ) : null}
            <label className="panel-row">
              <input type="checkbox" checked={step.review != null} onChange={(e) => patch(step.id, { review: e.target.checked ? { criteria: '', max_revisions: Math.min(1, maxRevisions) } : null })} />
              Independent critic reviews this step
            </label>
            {step.review ? (
              <div className="panel-row">
                <label className="field-label" htmlFor={`${prefix}-criteria`}>Acceptance criteria</label>
                <input id={`${prefix}-criteria`} className="field-control" maxLength={1000} value={step.review.criteria} onChange={(e) => patch(step.id, { review: { ...step.review!, criteria: e.target.value } })} />
                <label className="field-label" htmlFor={`${prefix}-rev`}>Max revisions</label>
                <input id={`${prefix}-rev`} className="field-control" type="number" min={0} max={maxRevisions} value={step.review.max_revisions} onChange={(e) => patch(step.id, { review: { ...step.review!, max_revisions: Math.max(0, Math.min(maxRevisions, Number(e.target.value) || 0)) } })} />
              </div>
            ) : null}
            <div className="panel-row">
              <span className="panel-muted">{agentName(step.agent_id)}</span>
              <button type="button" className="button-secondary panel-button-sm" disabled={busy || steps.length <= 1} onClick={() => setSteps((c) => removeStep(c, step.id))}>Remove step</button>
            </div>
          </fieldset>
        );
      })}
      <div className="panel-row">
        <button type="button" className="button-secondary panel-button-sm" disabled={busy || steps.length >= 50} onClick={add}>Add step</button>
        <button type="button" className="button-secondary panel-button-sm" disabled={busy || !dirty} onClick={() => setSteps(clone(initial))}>Discard edits</button>
        <button type="button" className="button-primary panel-button-sm" disabled={busy || !dirty || problem != null} onClick={() => void onSave(steps)}>Save plan</button>
      </div>
      {problem ? <div className="state-error" role="alert">{problem}</div> : null}
      {approvalExpired ? <div className="state-error" role="alert">The approval request expired. Save the plan again to request a new approval.</div> : null}
      <div className="panel-row">
        <button type="button" className="button-primary panel-button-sm" disabled={busy || dirty || problem != null || approvalExpired} onClick={() => void onApprove()}>
          Approve and start
        </button>
        <label className="field-label" htmlFor={`plan-${runId}-reason`}>Reason (optional)</label>
        <input id={`plan-${runId}-reason`} className="field-control" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
        <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void onReject(reason)}>Reject plan</button>
      </div>
      {dirty ? <span className="panel-muted">You have unsaved changes — approval is disabled until you save.</span> : null}
    </div>
  );
}

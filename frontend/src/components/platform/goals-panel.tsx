'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { listProjects } from '@/lib/api/workspaces';
import { cancelWorkflowRun, listWorkflowRuns, retryWorkflowRun, startGoalRun } from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';
import type { WorkflowRun } from '@/types/platform';
import { Card, Empty, ErrorNote, Loading, PanelPage } from '@/components/ui/panel';
import { GoalRunView } from '@/components/platform/goal-run-view';

const isOpen = (run: WorkflowRun) => run.status === 'queued' || run.status === 'running';

export function GoalsPanel(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [goal, setGoal] = useState('');
  const [projectId, setProjectId] = useState('');
  const [maxTokens, setMaxTokens] = useState('');
  const [minutes, setMinutes] = useState('');
  const { busy, act } = useAction(setError);
  const projects = useLoader((req) => listProjects(req, { limit: 100 }));
  // Live while any run is open.
  const runs = useLoader((req) => listWorkflowRuns(req, undefined, 'goal'), [], 2500);

  const start = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    const budget: { max_tokens?: number; max_duration_seconds?: number } = {};
    if (maxTokens.trim()) budget.max_tokens = Number(maxTokens);
    if (minutes.trim()) budget.max_duration_seconds = Math.round(Number(minutes) * 60);
    if (await act(() => startGoalRun(r, goal.trim(), projectId ? Number(projectId) : null, budget))) {
      setGoal('');
      await runs.reload();
    }
  };
  const retry = async (run: WorkflowRun) => {
    // A run that stopped on its token budget needs a higher ceiling to go on.
    const raise = run.error?.startsWith('Stopped: Token') && run.budget ? { max_tokens: Math.ceil(run.budget.max_tokens * 1.5) } : undefined;
    if (await act(() => retryWorkflowRun(r, run.id, raise))) await runs.reload();
  };

  return (
    <PanelPage title="Goals" description="Describe an objective. The platform plans it into steps, delegates each to a suitable agent, has an independent critic check the important ones, and stops at your budget. Failed runs resume without repeating finished steps.">
      <ErrorNote message={error ?? runs.error ?? projects.error} />
      <Card title="New goal">
        <form className="panel-stack" onSubmit={(e) => void start(e)}>
          <label className="field-label" htmlFor="goal-text">Goal</label>
          <textarea id="goal-text" className="field-control panel-textarea" required minLength={8} maxLength={4000} value={goal} onChange={(e) => setGoal(e.target.value)} />
          <label className="field-label" htmlFor="goal-project">Project (shares its memory with the run)</label>
          <select id="goal-project" className="field-control" value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            <option value="">No project</option>
            {projects.data?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
          <label className="field-label" htmlFor="goal-tokens">Token budget (optional)</label>
          <input id="goal-tokens" className="field-control" type="number" min={1000} max={5000000} value={maxTokens} onChange={(e) => setMaxTokens(e.target.value)} />
          <label className="field-label" htmlFor="goal-minutes">Time limit in minutes (optional)</label>
          <input id="goal-minutes" className="field-control" type="number" min={1} max={1440} value={minutes} onChange={(e) => setMinutes(e.target.value)} />
          <button type="submit" className="button-primary panel-button-sm" disabled={busy || goal.trim().length < 8}>Start goal run</button>
        </form>
      </Card>

      <Card title="Goal runs">
        {runs.loading && !runs.data ? <Loading /> : null}
        {runs.data && runs.data.length === 0 ? <Empty>No goal runs yet.</Empty> : null}
        {runs.data?.map((run) => (
          <div key={run.id} className="panel-stack">
            <GoalRunView run={run} />
            <div className="panel-row">
              {isOpen(run) ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void act(() => cancelWorkflowRun(r, run.id)).then(() => runs.reload())}>Cancel run</button> : null}
              {run.status === 'failed' ? <button type="button" className="button-secondary panel-button-sm" disabled={busy} onClick={() => void retry(run)}>Resume (keeps finished steps)</button> : null}
            </div>
          </div>
        ))}
      </Card>
    </PanelPage>
  );
}

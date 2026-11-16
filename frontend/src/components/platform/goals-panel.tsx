'use client';

import { useState, type FormEvent, type ReactElement } from 'react';

import { useAuth } from '@/components/providers/auth-provider';
import { getAgents, getModels } from '@/lib/api/catalog';
import { listProjects } from '@/lib/api/workspaces';
import {
  cancelWorkflowRun, decideGoalPlan, editGoalPlan, listApprovals, listWorkflowRuns, pauseWorkflowRun,
  resumeWorkflowRun, retryWorkflowRun, startGoalRun,
} from '@/lib/api/platform';
import { useAction, useLoader } from '@/lib/use-loader';
import type { RunBudget, WorkflowRun, WorkflowStepDef } from '@/types/platform';
import { Card, Empty, ErrorNote, Loading, PanelPage } from '@/components/ui/panel';
import { GoalRunView, type GoalRunActions } from '@/components/platform/goal-run-view';

export function GoalsPanel(): ReactElement {
  const { requestAuthenticated: r } = useAuth();
  const [error, setError] = useState<string | null>(null);
  const [goal, setGoal] = useState('');
  const [projectId, setProjectId] = useState('');
  const [maxTokens, setMaxTokens] = useState('');
  const [maxCost, setMaxCost] = useState('');
  const [minutes, setMinutes] = useState('');
  const [criticModel, setCriticModel] = useState('');
  const [reviewPlan, setReviewPlan] = useState(true);
  const { busy, act } = useAction(setError);
  const projects = useLoader((req) => listProjects(req, { limit: 100 }));
  const agents = useLoader((req) => getAgents(req));
  const models = useLoader((req) => getModels(req));
  // Live: runs and pending approvals refresh while the page is open.
  const runs = useLoader((req) => listWorkflowRuns(req, undefined, 'goal'), [], 2500);
  const pending = useLoader((req) => listApprovals(req, 'pending'), [], 5000);
  const pendingIds = pending.data ? new Set(pending.data.map((a) => a.id)) : null;

  const start = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    const budget: Partial<RunBudget> = {};
    if (maxTokens.trim()) budget.max_tokens = Number(maxTokens);
    if (maxCost.trim()) budget.max_cost_usd = Number(maxCost);
    if (minutes.trim()) budget.max_duration_seconds = Math.round(Number(minutes) * 60);
    const ok = await act(() => startGoalRun(r, goal.trim(), projectId ? Number(projectId) : null, {
      budget,
      require_plan_approval: reviewPlan,
      critic_model: criticModel || null,
    }));
    if (ok) {
      setGoal('');
      await runs.reload();
    }
  };

  const reloadAll = async () => { await Promise.all([runs.reload(), pending.reload()]); };

  const actionsFor = (run: WorkflowRun): GoalRunActions => ({
    busy,
    onCancel: () => void act(() => cancelWorkflowRun(r, run.id)).then(reloadAll),
    onPause: () => void act(() => pauseWorkflowRun(r, run.id)).then(reloadAll),
    onResume: () => void act(() => resumeWorkflowRun(r, run.id)).then(reloadAll),
    onRetry: () => {
      // A run that stopped on a limit needs a higher ceiling to go on.
      const stopped = run.error?.startsWith('Stopped: ') && run.budget;
      const raise: Partial<RunBudget> | undefined = stopped && run.budget
        ? run.error?.includes('Cost')
          ? { max_cost_usd: Math.ceil((run.budget.max_cost_usd ?? 1) * 1.5 * 100) / 100 }
          : run.error?.includes('Token') ? { max_tokens: Math.ceil(run.budget.max_tokens * 1.5) } : undefined
        : undefined;
      void act(() => retryWorkflowRun(r, run.id, raise)).then(reloadAll);
    },
    onSavePlan: async (steps: WorkflowStepDef[]) => {
      const ok = await act(() => editGoalPlan(r, run.id, steps));
      await reloadAll();
      return ok;
    },
    onApprovePlan: async () => { const ok = await act(() => decideGoalPlan(r, run.id, 'approve')); await reloadAll(); return ok; },
    onRejectPlan: async (reason: string) => { const ok = await act(() => decideGoalPlan(r, run.id, 'reject', reason)); await reloadAll(); return ok; },
  });

  return (
    <PanelPage title="Goals" description="Describe an objective. The platform plans it into steps, lets you review and edit the plan, delegates each step to a suitable agent, has an independent critic check the important ones, and stops at your budget. You can pause, resume or cancel at any time; failed runs resume without repeating finished steps.">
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
          <label className="panel-row">
            <input type="checkbox" checked={reviewPlan} onChange={(e) => setReviewPlan(e.target.checked)} />
            Let me review and approve the plan before it runs
          </label>
          <label className="field-label" htmlFor="goal-critic">Critic model (optional — a different model than the executors gives an independent check)</label>
          <select id="goal-critic" className="field-control" value={criticModel} onChange={(e) => setCriticModel(e.target.value)}>
            <option value="">Platform default</option>
            {models.data?.map((m) => <option key={m.model_id} value={m.model_id}>{m.display_name}</option>)}
          </select>
          <label className="field-label" htmlFor="goal-tokens">Token budget (optional)</label>
          <input id="goal-tokens" className="field-control" type="number" min={1000} max={5000000} value={maxTokens} onChange={(e) => setMaxTokens(e.target.value)} />
          <label className="field-label" htmlFor="goal-cost">Cost limit in USD (optional)</label>
          <input id="goal-cost" className="field-control" type="number" min={0.01} step={0.01} value={maxCost} onChange={(e) => setMaxCost(e.target.value)} />
          <label className="field-label" htmlFor="goal-minutes">Time limit in minutes (optional)</label>
          <input id="goal-minutes" className="field-control" type="number" min={1} max={1440} value={minutes} onChange={(e) => setMinutes(e.target.value)} />
          <button type="submit" className="button-primary panel-button-sm" disabled={busy || goal.trim().length < 8}>Start goal run</button>
        </form>
      </Card>

      <Card title="Goal runs">
        {runs.loading && !runs.data ? <Loading /> : null}
        {runs.data && runs.data.length === 0 ? <Empty>No goal runs yet.</Empty> : null}
        {runs.data?.map((run) => (
          <GoalRunView
            key={run.id}
            run={run}
            agents={agents.data ?? []}
            actions={actionsFor(run)}
            approvalExpired={
              run.status === 'planned' && pendingIds != null && run.config?.plan_approval_id != null
                ? !pendingIds.has(run.config.plan_approval_id)
                : false
            }
          />
        ))}
      </Card>
    </PanelPage>
  );
}

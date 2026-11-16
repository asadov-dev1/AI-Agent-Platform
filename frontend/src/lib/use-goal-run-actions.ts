'use client';

import { useAuth } from '@/components/providers/auth-provider';
import {
  cancelWorkflowRun, decideGoalPlan, editGoalPlan, pauseWorkflowRun, resumeWorkflowRun, retryWorkflowRun,
} from '@/lib/api/platform';
import type { GoalRunActions } from '@/components/platform/goal-run-view';
import type { RunBudget, WorkflowRun, WorkflowStepDef } from '@/types/platform';

/**
 * The controls of an autonomous run (cancel, pause, resume, retry, edit and
 * decide the plan), shared by the Goals and Research Lab pages -- research
 * executes as a goal run, so both use the same endpoints.
 */
export function useGoalRunActions(
  act: (fn: () => Promise<unknown>) => Promise<boolean>,
  busy: boolean,
  reload: () => Promise<unknown>,
): (run: Pick<WorkflowRun, 'id' | 'error' | 'budget'>) => GoalRunActions {
  const { requestAuthenticated: r } = useAuth();
  return (run) => ({
    busy,
    onCancel: () => void act(() => cancelWorkflowRun(r, run.id)).then(reload),
    onPause: () => void act(() => pauseWorkflowRun(r, run.id)).then(reload),
    onResume: () => void act(() => resumeWorkflowRun(r, run.id)).then(reload),
    onRetry: () => {
      // A run that stopped on a limit needs a higher ceiling to go on.
      const stopped = run.error?.startsWith('Stopped: ') && run.budget;
      const raise: Partial<RunBudget> | undefined = stopped && run.budget
        ? run.error?.includes('Cost')
          ? { max_cost_usd: Math.ceil((run.budget.max_cost_usd ?? 1) * 1.5 * 100) / 100 }
          : run.error?.includes('Token') ? { max_tokens: Math.ceil(run.budget.max_tokens * 1.5) } : undefined
        : undefined;
      void act(() => retryWorkflowRun(r, run.id, raise)).then(reload);
    },
    onSavePlan: async (steps: WorkflowStepDef[]) => {
      const ok = await act(() => editGoalPlan(r, run.id, steps));
      await reload();
      return ok;
    },
    onApprovePlan: async () => { const ok = await act(() => decideGoalPlan(r, run.id, 'approve')); await reload(); return ok; },
    onRejectPlan: async (reason: string) => { const ok = await act(() => decideGoalPlan(r, run.id, 'reject', reason)); await reload(); return ok; },
  });
}

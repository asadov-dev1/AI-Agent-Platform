import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { GoalPlanEditor } from '@/components/platform/goal-plan-editor';
import { GoalRunView, type GoalRunActions } from '@/components/platform/goal-run-view';
import * as api from '@/lib/api/platform';
import { nextStepId, planWaves, removeStep, summarizeAgentActivity, validatePlan } from '@/lib/goal-plan';
import type { WorkflowRun, WorkflowStepDef } from '@/types/platform';

afterEach(cleanup);

const step = (id: string, deps: string[] = [], prompt = 'do it'): WorkflowStepDef =>
  ({ id, name: id, agent_id: 'general_agent', prompt, depends_on: deps, review: null });
const agents = [{ agent_id: 'general_agent', display_name: 'General', description: '', capabilities: [] }];

describe('plan helpers', () => {
  it('validates like the server', () => {
    expect(validatePlan([])).toMatch(/at least one/);
    expect(validatePlan([step('a'), step('a')])).toMatch(/unique/);
    expect(validatePlan([step('a', ['ghost'])])).toMatch(/unknown step/);
    expect(validatePlan([step('a', ['b']), step('b', ['a'])])).toMatch(/cycle/);
    expect(validatePlan([step('a', [], 'use {{steps.b.output}}'), step('b')])).toMatch(/without depending/);
    expect(validatePlan([step('a', [], '{{input}}'), step('b', ['a'], '{{steps.a.output}}')])).toBeNull();
  });
  it('groups parallel stages and removes references', () => {
    expect(planWaves([step('a'), step('b'), step('c', ['a', 'b'])])).toEqual([['a', 'b'], ['c']]);
    const out = removeStep([step('a'), step('b', ['a'], 'x {{steps.a.output}}')], 'a');
    expect(out).toHaveLength(1);
    expect(out[0].depends_on).toEqual([]);
    expect(validatePlan(out)).toBeNull();
    expect(nextStepId(['new_step'], 'New step')).toBe('new_step_2');
  });
  it('summarises agent activity incl. critic verdicts and hand-offs', () => {
    const rows = summarizeAgentActivity({
      step_results: [
        { id: 'a', name: 'a', agent_id: 'general_agent', status: 'completed', output: 'x', error: null, tokens: 10, latency_ms: 1000 },
        { id: 'b', name: 'b', agent_id: 'coder_agent', status: 'failed', output: null, error: 'e', tokens: 5, latency_ms: 3000 },
      ],
      decisions: [
        { at: '', kind: 'review', step: 'a', outcome: 'passed' },
        { at: '', kind: 'redelegation', step: 'a', to_agent: 'general_agent' },
      ],
    });
    const general = rows.find((r) => r.agent_id === 'general_agent')!;
    expect(general).toMatchObject({ completed: 1, tokens: 10, reviewsPassed: 1, handedOffTo: 1, avgLatencyMs: 1000 });
    expect(rows.find((r) => r.agent_id === 'coder_agent')!.failed).toBe(1);
  });
});

describe('GoalPlanEditor', () => {
  const setup = (over: Partial<React.ComponentProps<typeof GoalPlanEditor>> = {}) => {
    const onSave = vi.fn().mockResolvedValue(true);
    const props = {
      runId: 1, initial: [step('a'), step('b', ['a'])], agents, maxRevisions: 1, busy: false,
      onSave, onApprove: vi.fn(), onReject: vi.fn(), ...over,
    };
    render(<GoalPlanEditor {...props} />);
    return { ...props, onSave };
  };
  it('approves an unmodified plan and rejects with a reason', () => {
    const p = setup();
    fireEvent.click(screen.getByRole('button', { name: 'Approve and start' }));
    fireEvent.change(screen.getByLabelText('Reason (optional)'), { target: { value: 'too broad' } });
    fireEvent.click(screen.getByRole('button', { name: 'Reject plan' }));
    expect(p.onApprove).toHaveBeenCalled();
    expect(p.onReject).toHaveBeenCalledWith('too broad');
  });
  it('blocks approval while edits are unsaved and saves the edited steps', () => {
    const p = setup();
    fireEvent.change(screen.getByLabelText('Instructions', { selector: '#plan-1-a-prompt' }), { target: { value: 'new text' } });
    expect((screen.getByRole('button', { name: 'Approve and start' }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Save plan' }));
    expect(p.onSave).toHaveBeenCalledTimes(1);
    expect((p.onSave.mock.calls[0][0] as WorkflowStepDef[])[0].prompt).toBe('new text');
  });
  it('shows validation problems and disables saving', () => {
    setup();
    fireEvent.change(screen.getByLabelText('Instructions', { selector: '#plan-1-a-prompt' }), { target: { value: '' } });
    expect(screen.getByRole('alert').textContent).toMatch(/needs instructions/);
    expect((screen.getByRole('button', { name: 'Save plan' }) as HTMLButtonElement).disabled).toBe(true);
  });
  it('removes a step and adds a new one', () => {
    setup();
    fireEvent.click(screen.getAllByRole('button', { name: 'Remove step' })[1]);
    expect(screen.queryByText(/Step 2/)).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Add step' }));
    expect(screen.getByText(/Step 2: new_step/)).toBeTruthy();
  });
  it('requires re-saving when the approval expired', () => {
    setup({ approvalExpired: true });
    expect((screen.getByRole('button', { name: 'Approve and start' }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe('GoalRunView', () => {
  const run = (over: Partial<WorkflowRun>): WorkflowRun => ({
    id: 3, workflow_id: null, goal: 'Do it', project_id: null,
    budget: { max_tokens: 1000, max_duration_seconds: 600, max_revisions: 1 }, deadline_at: null,
    decisions: [], config: null, attempt: 0, pause_requested: false,
    definition: { steps: [step('a')] }, status: 'running', trigger: 'goal', input: '', step_results: [],
    output: null, error: null, total_tokens: 100, cost_usd: '0.000000', created_at: '2026-01-01T00:00:00Z',
    started_at: null, completed_at: null, ...over,
  });
  const actions = (): GoalRunActions => ({
    busy: false, onCancel: vi.fn(), onPause: vi.fn(), onResume: vi.fn(), onRetry: vi.fn(),
    onSavePlan: vi.fn(), onApprovePlan: vi.fn(), onRejectPlan: vi.fn(),
  });
  it('offers pause/cancel while running and resume when paused', () => {
    const a = actions();
    const { rerender } = render(<GoalRunView run={run({})} agents={agents} actions={a} />);
    fireEvent.click(screen.getByRole('button', { name: 'Pause' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel run' }));
    expect(a.onPause).toHaveBeenCalled();
    expect(a.onCancel).toHaveBeenCalled();
    rerender(<GoalRunView run={run({ status: 'paused' })} agents={agents} actions={a} />);
    fireEvent.click(screen.getByRole('button', { name: 'Resume' }));
    expect(a.onResume).toHaveBeenCalled();
    expect(screen.queryByRole('button', { name: 'Pause' })).toBeNull();
  });
  it('shows the plan editor for a planned run and the merged result with conflicts', () => {
    render(<GoalRunView run={run({ status: 'planned', config: { plan_approval_id: 9 } })} agents={agents} actions={actions()} />);
    expect((screen.getByRole('button', { name: 'Approve and start' }) as HTMLButtonElement).disabled).toBe(false);
    cleanup();
    render(<GoalRunView agents={agents} actions={actions()} run={run({
      status: 'completed', output: 'Final', decisions: [
        { at: '2026-01-01T00:00:00Z', kind: 'merge', outcome: 'merged', branches: ['a'], unresolved: 0,
          conflicts: [{ topic: 'date', resolution: '2024', basis: 'evidence' }] },
      ],
    })} />);
    expect(screen.getByText('Final')).toBeTruthy();
    expect(screen.getByText('resolved by evidence')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Cancel run' })).toBeNull();
  });
  it('waits for a step approval instead of offering resume, and shows recovery and partial results', () => {
    const gated = { ...step('b', ['a']), requires_approval: true };
    render(<GoalRunView agents={agents} actions={actions()} run={run({
      status: 'paused', definition: { steps: [step('a'), gated] },
      config: { step_approvals: { b: 7 }, awaiting_approval: ['b'] },
      step_results: [
        { id: 'a', name: 'a', agent_id: 'general_agent', status: 'completed', output: 'x', error: null, tokens: 1, latency_ms: 1, recoveries: 1 },
        { id: 'b', name: 'b', agent_id: 'general_agent', status: 'pending', output: null, error: null, tokens: 0, latency_ms: null, approval: 'pending' },
      ],
      decisions: [
        { at: '', kind: 'recovered', interrupted: ['a'], reused_steps: [], exhausted: [] },
        { at: '', kind: 'step_awaiting_approval', step: 'b', approval_id: 7 },
      ],
    })} />);
    expect(screen.queryByRole('button', { name: 'Resume' })).toBeNull();
    expect(screen.getByText(/Waiting for your approval of b/)).toBeTruthy();
    expect(screen.getByText('approval: pending')).toBeTruthy();
    expect(screen.getByText('re-run after 1 interruption(s)')).toBeTruthy();
    expect(screen.getByText(/Recovered after a worker failure; re-running interrupted a/)).toBeTruthy();
    cleanup();
    render(<GoalRunView agents={agents} actions={actions()} run={run({
      status: 'completed', output: 'Half', partial: true,
      decisions: [{ at: '', kind: 'partial_completion', failed_steps: ['a'] }],
    })} />);
    expect(screen.getByText('partial')).toBeTruthy();
    expect(screen.getByText(/Completed without failed step\(s\): a/)).toBeTruthy();
  });
  it('shows reused and uncertain tool operations', () => {
    render(<GoalRunView agents={agents} actions={actions()} run={run({
      status: 'completed', output: 'Done',
      step_results: [
        { id: 'a', name: 'a', agent_id: 'general_agent', status: 'completed', output: 'x', error: null, tokens: 1, latency_ms: 1, replayed_operations: 2, uncertain_operations: [9] },
      ],
      decisions: [
        { at: '', kind: 'operations_replayed', step: 'a', operations: [3, 4], tools: ['integration_call'] },
        { at: '', kind: 'operation_uncertain', step: 'a', operations: [9], tools: ['browser'] },
      ],
    })} />);
    expect(screen.getByText('2 completed action(s) reused')).toBeTruthy();
    expect(screen.getByText(/1 action\(s\) with uncertain outcome/)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Review' }).getAttribute('href')).toMatch(/^\/operations#op-\d+$/);
    expect(screen.getByText(/"a" reused 2 completed action\(s\) \(integration_call\) instead of repeating them/)).toBeTruthy();
    expect(screen.getByText(/"a" has 1 action\(s\) with an uncertain outcome \(browser\)/)).toBeTruthy();
  });
});

describe('goal control API routes', () => {
  it('calls the documented endpoints', async () => {
    const calls: Array<{ path: string; init?: RequestInit & { json?: unknown } }> = [];
    const request = (async (path: string, init?: RequestInit & { json?: unknown }) => { calls.push({ path, init }); }) as unknown as api.AuthenticatedRequest;
    await api.startGoalRun(request, 'goal text', null, { require_plan_approval: false, critic_model: 'm/x', budget: { max_cost_usd: 2 } });
    await api.editGoalPlan(request, 4, [step('a')]);
    await api.decideGoalPlan(request, 4, 'approve');
    await api.decideGoalPlan(request, 4, 'reject', 'no');
    await api.pauseWorkflowRun(request, 4);
    await api.resumeWorkflowRun(request, 4);
    expect(calls.map((c) => `${c.init?.method} ${c.path}`)).toEqual([
      'POST /api/v1/workflow-runs/goal', 'PUT /api/v1/workflow-runs/4/plan', 'POST /api/v1/workflow-runs/4/plan/approve',
      'POST /api/v1/workflow-runs/4/plan/reject', 'POST /api/v1/workflow-runs/4/pause', 'POST /api/v1/workflow-runs/4/resume',
    ]);
    expect(calls[0].init?.json).toEqual({ goal: 'goal text', project_id: null, budget: { max_cost_usd: 2 }, require_plan_approval: false, critic_model: 'm/x' });
    expect(calls[3].init?.json).toEqual({ reason: 'no' });
  });
});

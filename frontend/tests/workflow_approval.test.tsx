import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    status: 'authenticated',
    requestAuthenticated: async () => [],
  }),
}));

vi.mock('@/lib/api/platform', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api/platform')>();
  return {
    ...actual,
    listWorkflows: vi.fn(),
    listWorkflowTemplates: vi.fn(),
    listWorkflowRuns: vi.fn(),
    updateWorkflow: vi.fn(),
    createWorkflow: vi.fn(),
  };
});

vi.mock('@/lib/api/catalog', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api/catalog')>();
  return { ...actual, getAgents: vi.fn() };
});

import { WorkflowEditor } from '@/components/platform/workflow-editor';
import { WorkflowsPanel } from '@/components/platform/workflows-panel';
import * as catalogApi from '@/lib/api/catalog';
import * as platformApi from '@/lib/api/platform';
import type { WorkflowItem, WorkflowRun, WorkflowStepDef } from '@/types/platform';

beforeAll(() => {
  if (!('setPointerCapture' in HTMLElement.prototype)) {
    Object.defineProperty(HTMLElement.prototype, 'setPointerCapture', { value: () => undefined, configurable: true });
  }
});

const step: WorkflowStepDef = {
  id: 'step_1',
  name: 'Step 1',
  agent_id: 'general_agent',
  prompt: '{{input}}',
  depends_on: [],
  position: { x: 40, y: 40 },
};

const workflow: WorkflowItem = {
  id: 5,
  owner_id: 1,
  project_id: null,
  name: 'Nightly report',
  description: 'Original description',
  definition: { steps: [step] },
  is_enabled: false,
  schedule_interval_minutes: 60,
  schedule_input: 'seed input',
  next_run_at: null,
  is_template: false,
  trigger_event: null,
  chain_source_id: null,
  chain_on: null,
  has_webhook: false,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
};

beforeEach(() => {
  vi.mocked(platformApi.listWorkflows).mockResolvedValue([workflow]);
  vi.mocked(platformApi.listWorkflowTemplates).mockResolvedValue([]);
  vi.mocked(platformApi.listWorkflowRuns).mockResolvedValue([]);
  vi.mocked(platformApi.updateWorkflow).mockResolvedValue(workflow);
  vi.mocked(catalogApi.getAgents).mockResolvedValue([
    { agent_id: 'general_agent', display_name: 'General agent' } as never,
  ]);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('WorkflowEditor approval gate', () => {
  it('edits requires_approval on the selected step and summarizes it on the node', () => {
    const onChange = vi.fn();
    const { rerender } = render(<WorkflowEditor steps={[step]} onChange={onChange} agents={[]} />);
    fireEvent.pointerDown(screen.getByText('Step 1'), { pointerId: 1 });
    fireEvent.click(screen.getByLabelText('Wait for my approval before this step starts'));

    expect(onChange).toHaveBeenCalledTimes(1);
    const emitted = onChange.mock.calls[0][0] as WorkflowStepDef[];
    expect(emitted[0].requires_approval).toBe(true);

    rerender(<WorkflowEditor steps={[{ ...step, requires_approval: true }]} agents={[]} readOnly />);
    expect(screen.getByText('general_agent · approval')).toBeTruthy();
  });
});

describe('WorkflowsPanel save and run approval', () => {
  it('preserves description, enabled state and schedule input while editing', async () => {
    render(<WorkflowsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));

    expect((screen.getByLabelText('Description') as HTMLInputElement).value).toBe('Original description');
    expect((screen.getByLabelText('Workflow enabled') as HTMLInputElement).checked).toBe(false);
    expect((screen.getByLabelText('Input for scheduled runs (optional)') as HTMLInputElement).value).toBe('seed input');

    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    await waitFor(() => expect(platformApi.updateWorkflow).toHaveBeenCalled());
    expect(platformApi.updateWorkflow).toHaveBeenCalledWith(
      expect.any(Function),
      5,
      expect.objectContaining({
        name: 'Nightly report',
        description: 'Original description',
        is_enabled: false,
        schedule_interval_minutes: 60,
        schedule_input: 'seed input',
      }),
    );
  });

  it('shows step approval state and links paused approval runs to /approvals', async () => {
    const pausedRun = {
      id: 42,
      workflow_id: 5,
      goal: null,
      project_id: null,
      budget: null,
      deadline_at: null,
      decisions: [],
      config: { awaiting_approval: ['step_1'], step_approvals: { step_1: 9 } },
      attempt: 1,
      pause_requested: false,
      definition: { steps: [step] },
      status: 'paused',
      trigger: 'manual',
      input: '',
      step_results: [{
        id: 'step_1', name: 'Step 1', agent_id: 'general_agent', status: 'pending',
        approval: 'pending', output: null, error: null, tokens: 0, latency_ms: null,
      }],
      output: null,
      error: null,
      total_tokens: 0,
      cost_usd: '0',
      created_at: '2026-12-01T00:00:00Z',
      started_at: null,
      completed_at: null,
    } as WorkflowRun;
    vi.mocked(platformApi.listWorkflowRuns).mockResolvedValue([pausedRun]);

    render(<WorkflowsPanel />);
    expect(await screen.findByText(/Waiting for your approval of step_1/)).toBeTruthy();
    const link = screen.getByRole('link', { name: 'Approvals' });
    expect(link.getAttribute('href')).toBe('/approvals');
    expect(screen.getByText('approval: pending')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Resume' })).toBeNull();
  });
});

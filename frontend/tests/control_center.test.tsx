import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async () => [],
    getAccessToken: () => 'tok',
    refreshSession: async () => undefined,
  }),
}));
vi.mock('@/lib/api/autonomy', () => ({
  listAutonomousProjects: vi.fn(async () => []),
  getAutonomousProject: vi.fn(),
  createAutonomousProject: vi.fn(async () => ({ id: 9 })),
  projectAction: vi.fn(async () => ({})),
  updateProjectBudget: vi.fn(async () => ({})),
  milestoneAction: vi.fn(async () => ({})),
  getPerformance: vi.fn(),
  getInsights: vi.fn(async () => []),
}));

import { BucketTable } from '@/components/platform/autonomy-performance';
import { InsightList } from '@/components/platform/autonomy-insights';
import { RunEvidence } from '@/components/platform/autonomy-evidence';
import { AutonomousProjectsSection, ProjectDetail } from '@/components/platform/autonomy-projects';
import { describeDecision } from '@/components/platform/goal-run-view';
import * as autonomyApi from '@/lib/api/autonomy';
import { fallbackCount, reviewEntries, routingEntries, slugify, validateMilestones, verificationRounds } from '@/lib/autonomy';
import type { AutonomousProjectDetail, Milestone, MilestoneInput } from '@/types/autonomy';
import type { RunDecision, WorkflowRun } from '@/types/platform';

afterEach(() => { cleanup(); vi.clearAllMocks(); });

const ms = (over: Partial<MilestoneInput>): MilestoneInput =>
  ({ id: 'a', title: 'A', goal: 'do the first thing', depends_on: [], requires_approval: false, ...over });

describe('milestone helpers', () => {
  it('validates like the server', () => {
    expect(validateMilestones([])).toMatch(/at least one/);
    expect(validateMilestones([ms({}), ms({})])).toMatch(/unique/);
    expect(validateMilestones([ms({ id: 'Bad Id' })])).toMatch(/lowercase/);
    expect(validateMilestones([ms({ goal: 'short' })])).toMatch(/at least 8/);
    expect(validateMilestones([ms({ depends_on: ['zz'] })])).toMatch(/invalid dependency/);
    expect(validateMilestones([ms({ id: 'a', depends_on: ['b'] }), ms({ id: 'b', depends_on: ['a'] })])).toMatch(/cycle/);
    expect(validateMilestones([ms({ id: 'a' }), ms({ id: 'b', depends_on: ['a'] })])).toBeNull();
  });
  it('makes unique slugs', () => {
    expect(slugify('Build the Assets!', [])).toBe('build-the-assets');
    expect(slugify('Build the Assets!', ['build-the-assets'])).toBe('build-the-assets-2');
    expect(slugify('???', [])).toBe('milestone');
  });
});

const decisions: RunDecision[] = [
  { at: '', kind: 'review', step: 'research', round: 1, outcome: 'rejected', feedback: 'cite a source' },
  { at: '', kind: 'review', step: 'research', round: 2, outcome: 'passed' },
  { at: '', kind: 'routing', step: 'research', model: 'strong/m', reason: 'best research fit' },
  { at: '', kind: 'model_fallback', failed_model: 'a', next_model: 'b', reason: 'model_circuit_open' },
  { at: '', kind: 'verification', round: 1, outcome: 'unmet', unmet: 1, requirements: [
    { requirement: 'Cites sources', met: false, evidence_type: 'none', evidence: '', gap: 'no sources cited' }] },
  { at: '', kind: 'verification', round: 2, outcome: 'passed', requirements: [
    { requirement: 'Cites sources', met: true, evidence_type: 'output', evidence: 'according to [1]', gap: '' }] },
];

describe('decision extraction', () => {
  it('reads verification, reviews, routing and fallbacks', () => {
    expect(verificationRounds(decisions).map((r) => r.outcome)).toEqual(['unmet', 'passed']);
    expect(reviewEntries(decisions)).toHaveLength(2);
    expect(routingEntries(decisions)[0]).toMatchObject({ step: 'research', model: 'strong/m' });
    expect(fallbackCount(decisions)).toBe(1);
  });
  it('describes the new decision kinds', () => {
    expect(describeDecision(decisions[5])).toMatch(/verified/);
    expect(describeDecision(decisions[4])).toMatch(/1 unmet/);
    expect(describeDecision(decisions[2])).toMatch(/Routed "research" to model strong\/m/);
    expect(describeDecision(decisions[3])).toMatch(/b served the call/);
    expect(describeDecision({ at: '', kind: 'redelegation', step: 's', from_agent: 'x', to_agent: 'y', error: 'e', cause: 'review_rejected' }))
      .toMatch(/reviewer kept rejecting/);
  });
});

const run = (): WorkflowRun => ({
  id: 5, workflow_id: null, goal: 'Write the report', project_id: null, budget: null, deadline_at: null,
  decisions, config: null, attempt: 0, pause_requested: false, definition: { steps: [] }, status: 'completed',
  trigger: 'goal', input: '', step_results: [
    { id: 'research', name: 'Research', agent_id: 'research_agent', status: 'completed', output: 'x', error: null, tokens: 40, latency_ms: 900 },
  ], output: 'x', error: null, total_tokens: 40, cost_usd: '0.001000', created_at: '2026-01-01T00:00:00Z',
  started_at: null, completed_at: null,
});

describe('RunEvidence', () => {
  it('shows each requirement with its evidence or gap, the reviews and routing', () => {
    render(<RunEvidence run={run()} />);
    expect(screen.getByText(/Verification round 1/)).toBeTruthy();
    expect(screen.getByText(/Gap: no sources cited/)).toBeTruthy();
    expect(screen.getByText(/Evidence \(output\): according to \[1\]/)).toBeTruthy();
    expect(screen.getByLabelText('Reviews').textContent).toMatch(/cite a source/);
    expect(screen.getByLabelText('Agent activity').textContent).toMatch(/research_agent: 1 completed/);
    expect(screen.getByText(/research→strong\/m/)).toBeTruthy();
  });
  it('says so when nothing was verified', () => {
    render(<RunEvidence run={{ ...run(), decisions: [] }} />);
    expect(screen.getByText(/No verification was recorded/)).toBeTruthy();
    expect(screen.getByText(/No independent reviews/)).toBeTruthy();
  });
});

describe('insights and performance tables', () => {
  it('lists insights with their suggested action, or an empty state', () => {
    const { rerender } = render(<InsightList items={[]} />);
    expect(screen.getByText(/Nothing needs your attention/)).toBeTruthy();
    rerender(<InsightList items={[{
      kind: 'blocker', severity: 'critical', title: 'Project is blocked', detail: 'Milestone failed',
      resource_type: 'autonomous_project', resource_id: 1, action: { kind: 'resolve_milestone', label: 'Retry or skip' } }]} />);
    expect(screen.getByText('Project is blocked')).toBeTruthy();
    expect(screen.getByText(/Suggested: Retry or skip/)).toBeTruthy();
  });
  it('formats rates and missing values', () => {
    render(<BucketTable title="Agents" rows={{ coder_agent: {
      steps: 4, completion_rate: 0.75, review_pass_rate: null, revision_rate: null, reliability: 0.8333, avg_latency_ms: 1200, avg_tokens: 300 } }} />);
    const row = screen.getByRole('row', { name: /coder_agent/ });
    expect(row.textContent).toMatch(/75%/);
    expect(row.textContent).toMatch(/83%/);
    expect(row.textContent).toMatch(/—/);
    expect(row.textContent).toMatch(/1200 ms/);
  });
});

const milestone = (over: Partial<Milestone>): Milestone => ({
  id: 'a', title: 'Build', goal: 'g', depends_on: [], requires_approval: true, status: 'awaiting_approval', run_id: null,
  run_status: null, attempts: 0, summary: null, error: null, tokens: 0, cost_usd: '0.000000', started_at: null,
  completed_at: null, ...over,
});
const project = (over: Partial<AutonomousProjectDetail> = {}): AutonomousProjectDetail => ({
  id: 3, project_id: null, title: 'Launch', objective: 'Ship it', status: 'active', budget: { max_tokens: 5000 }, config: null,
  total_tokens: 100, cost_usd: '0.01', error: null, milestones: [milestone({})], progress: 0.5,
  created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z', completed_at: null,
  checkpoints: [{ at: '2026-01-01T00:00:00Z', kind: 'project_created', milestone: null, run_id: null, note: '1 milestones', tokens: null }],
  ...over,
});

describe('ProjectDetail oversight controls', () => {
  it('approves a gated milestone and pauses the project through the API', async () => {
    const reload = vi.fn(async () => undefined);
    render(<ProjectDetail project={project()} reload={reload} setError={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Approve milestone' }));
    await waitFor(() => expect(autonomyApi.milestoneAction).toHaveBeenCalledWith(expect.anything(), 3, 'a', 'approve'));
    fireEvent.click(screen.getByRole('button', { name: 'Pause project' }));
    await waitFor(() => expect(autonomyApi.projectAction).toHaveBeenCalledWith(expect.anything(), 3, 'pause'));
    expect(reload).toHaveBeenCalled();
  });
  it('offers retry/skip for a failed milestone and a budget edit only while paused', () => {
    const { rerender } = render(<ProjectDetail project={project({ status: 'blocked', milestones: [milestone({ status: 'failed', error: 'boom' })] })} reload={vi.fn()} setError={vi.fn()} />);
    expect(screen.getByRole('button', { name: 'Retry milestone' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Skip milestone' })).toBeTruthy();
    expect(screen.getByText('boom')).toBeTruthy();
    expect(screen.queryByLabelText('Token budget')).toBeNull();
    rerender(<ProjectDetail project={project({ status: 'paused', milestones: [] })} reload={vi.fn()} setError={vi.fn()} />);
    expect(screen.getByRole('button', { name: 'Resume project' })).toBeTruthy();
    expect((screen.getByLabelText('Token budget') as HTMLInputElement).value).toBe('5000');
  });
  it('does not cancel without confirmation', () => {
    vi.spyOn(window, 'confirm').mockReturnValue(false);
    render(<ProjectDetail project={project()} reload={vi.fn()} setError={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel project' }));
    expect(autonomyApi.projectAction).not.toHaveBeenCalled();
  });
});

describe('AutonomousProjectsSection', () => {
  it('creates a project with dependent milestones and an approval gate', async () => {
    render(<AutonomousProjectsSection />);
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Launch' } });
    fireEvent.change(screen.getByLabelText('Objective'), { target: { value: 'Ship the new product line' } });
    fireEvent.change(screen.getByLabelText('Milestone 1 title'), { target: { value: 'Research' } });
    fireEvent.change(screen.getByLabelText('Goal', { selector: '#ms-0-goal' }), { target: { value: 'Research the market' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add milestone' }));
    fireEvent.change(screen.getByLabelText('Milestone 2 title'), { target: { value: 'Build' } });
    fireEvent.change(screen.getByLabelText('Goal', { selector: '#ms-1-goal' }), { target: { value: 'Build the assets' } });
    fireEvent.click(screen.getByLabelText(/after “Research”/));
    fireEvent.click(screen.getAllByLabelText(/I must approve this milestone/)[1]);
    fireEvent.click(screen.getByRole('button', { name: 'Start project' }));
    await waitFor(() => expect(autonomyApi.createAutonomousProject).toHaveBeenCalled());
    const input = vi.mocked(autonomyApi.createAutonomousProject).mock.calls[0][1];
    expect(input.milestones).toEqual([
      expect.objectContaining({ id: 'research', depends_on: [], requires_approval: false }),
      expect.objectContaining({ id: 'build', depends_on: ['research'], requires_approval: true }),
    ]);
    expect(input.require_plan_approval).toBe(true);
  });
});

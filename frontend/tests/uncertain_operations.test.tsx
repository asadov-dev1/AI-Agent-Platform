import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({ isAuthenticated: true, requestAuthenticated: async () => [], getAccessToken: () => 'tok', refreshSession: async () => undefined }),
}));
vi.mock('@/lib/api/tool-operations', () => ({
  listToolOperations: vi.fn(),
  getToolOperation: vi.fn(),
  resolveToolOperation: vi.fn(),
  reconcileToolOperation: vi.fn(),
  newDecisionKey: vi.fn(() => 'op-key-0000000000000001'),
}));

import { OperationDetail, UncertainOperationsPanel, decisionLabel, resolutionLabel } from '@/components/platform/uncertain-operations';
import * as api from '@/lib/api/tool-operations';
import type { ToolOperationDetail } from '@/types/tool-operations';

afterEach(() => { cleanup(); vi.clearAllMocks(); });

const base: ToolOperationDetail = {
  id: 7, workflow_run_id: 3, execution_id: null, step_key: 's1', tool_id: 'integration_call', status: 'uncertain',
  side_effect: 'external', provider_idempotent: false, tries: 1, summary: { method: 'POST' }, error: 'The service did not answer',
  resolution: null, resolution_kind: null, has_result: false, reconcilable: true, created_at: '2026-11-29T10:00:00Z',
  started_at: '2026-11-29T10:00:00Z', finished_at: null, uncertain_at: '2026-11-29T10:00:05Z',
  reference: { request_id: 'abc' }, decisions: [],
};

describe('labels', () => {
  it('distinguishes verified results from owner confirmations', () => {
    expect(resolutionLabel({ status: 'completed', resolution: 'reconciled', resolution_kind: 'verified' })).toBe('Verified: took effect');
    expect(resolutionLabel({ status: 'completed', resolution: 'user_confirmed_completed', resolution_kind: 'owner_confirmed' })).toBe('Confirmed by you: took effect');
    expect(resolutionLabel({ status: 'failed', resolution: 'reconciled_not_executed', resolution_kind: 'verified' })).toBe('Verified: did not take effect');
    expect(decisionLabel({ actor: 'owner', outcome: 'applied', verified: false })).toBe('You recorded: took effect');
    expect(decisionLabel({ actor: 'reconciliation', outcome: 'unresolved', verified: false })).toMatch(/^Checked.*still unknown/);
  });
});

describe('OperationDetail', () => {
  it('shows tool, scope, reason and evidence; a final decision needs confirmation', async () => {
    vi.mocked(api.getToolOperation).mockResolvedValue(base);
    vi.mocked(api.resolveToolOperation).mockResolvedValue({ ...base, status: 'completed', resolution: 'user_confirmed_completed', resolution_kind: 'owner_confirmed' });
    const changed = vi.fn();
    render(<OperationDetail id={7} onChanged={changed} />);
    expect(await screen.findByText('integration_call')).toBeTruthy();
    expect(screen.getByText(/Goal\/workflow run #3/)).toBeTruthy();
    expect(screen.getByText('The service did not answer')).toBeTruthy();
    expect(screen.getByText(/"request_id": "abc"/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'It took effect' }));
    expect(api.resolveToolOperation).not.toHaveBeenCalled();
    expect(screen.getByRole('alertdialog').textContent).toMatch(/final and cannot be undone/);
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(api.resolveToolOperation).toHaveBeenCalledWith(expect.any(Function), 7, 'confirmed_applied', 'op-key-0000000000000001', undefined));
    await waitFor(() => expect(changed).toHaveBeenCalled());
  });

  it('checks the external system and offers no actions once settled', async () => {
    vi.mocked(api.getToolOperation).mockResolvedValueOnce(base).mockResolvedValue({
      ...base, status: 'completed', resolution: 'reconciled', resolution_kind: 'verified',
      decisions: [{ id: 1, actor: 'reconciliation', outcome: 'applied', verified: true, episode: 1, evidence: { result_excerpt: 'lookup HTTP 200' }, note: null, created_at: '2026-11-29T10:01:00Z' }],
    });
    vi.mocked(api.reconcileToolOperation).mockResolvedValue(base);
    render(<OperationDetail id={7} onChanged={() => undefined} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Check the external system' }));
    await waitFor(() => expect(screen.getByText('Verified: took effect')).toBeTruthy());
    expect(screen.getByText(/Verified by checking the external system/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'It took effect' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Check the external system' })).toBeNull();
  });

  it('hides the check when the tool cannot reconcile', async () => {
    vi.mocked(api.getToolOperation).mockResolvedValue({ ...base, reconcilable: false });
    render(<OperationDetail id={7} onChanged={() => undefined} />);
    expect(await screen.findByText(/only you can confirm/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Check the external system' })).toBeNull();
  });
});

describe('UncertainOperationsPanel', () => {
  it('lists uncertain and settled actions and shows an empty state', async () => {
    vi.mocked(api.listToolOperations).mockResolvedValue([]);
    render(<UncertainOperationsPanel />);
    expect(await screen.findByText('No actions with an uncertain outcome.')).toBeTruthy();
    cleanup();
    vi.mocked(api.listToolOperations).mockResolvedValue([base, { ...base, id: 8, status: 'completed', resolution: 'user_confirmed_completed', resolution_kind: 'owner_confirmed' }]);
    vi.mocked(api.getToolOperation).mockResolvedValue(base);
    render(<UncertainOperationsPanel />);
    expect(await screen.findByRole('list', { name: 'Uncertain actions' })).toBeTruthy();
    expect(screen.getByRole('list', { name: 'Settled actions' }).textContent).toMatch(/Confirmed by you/);
  });
});

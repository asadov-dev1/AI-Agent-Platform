import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ExecutionTimeline } from '@/components/chat/execution-timeline';
import type { ExecutionEventItem } from '@/types/api';

afterEach(cleanup);

const ev = (sequence: number, event_type: string, payload: Record<string, unknown> = {}): ExecutionEventItem => ({
  execution_id: 1, sequence, event_type, payload, created_at: '2026-01-01T00:00:00Z',
});
const props = { getModelDisplayName: (s: string) => s, getAgentDisplayName: (s: string) => s };

describe('ExecutionTimeline platform events', () => {
  it('offers approve/reject for an unresolved approval request and reports the decision', () => {
    const onDecide = vi.fn();
    render(<ExecutionTimeline {...props} onDecideApproval={onDecide} events={[
      ev(1, 'execution_started'),
      ev(2, 'approval_requested', { approval_id: 42, tool_id: 'http_fetch', risk_level: 'high', arguments: { url: 'https://example.com' } }),
    ]} />);
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }));
    expect(onDecide).toHaveBeenNthCalledWith(1, 42, 'approve');
    expect(onDecide).toHaveBeenNthCalledWith(2, 42, 'reject');
  });

  it('removes the buttons once the approval is resolved', () => {
    render(<ExecutionTimeline {...props} onDecideApproval={vi.fn()} events={[
      ev(1, 'approval_requested', { approval_id: 42, tool_id: 'http_fetch', risk_level: 'high', arguments: {} }),
      ev(2, 'approval_resolved', { approval_id: 42, status: 'approved' }),
    ]} />);
    expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();
    expect(screen.getByText('approved')).toBeTruthy();
  });

  it('shows Cancel only while the execution is still open', () => {
    const onCancel = vi.fn();
    const { rerender } = render(<ExecutionTimeline {...props} onCancel={onCancel} events={[ev(1, 'execution_started')]} />);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onCancel).toHaveBeenCalledTimes(1);
    for (const terminal of ['execution_completed', 'execution_failed', 'execution_cancelled']) {
      rerender(<ExecutionTimeline {...props} onCancel={onCancel} events={[ev(1, 'execution_started'), ev(2, terminal)]} />);
      expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull();
    }
  });

  it('renders memory recall and model fallback rows', () => {
    render(<ExecutionTimeline {...props} events={[
      ev(1, 'memory_recalled', { count: 3 }),
      ev(2, 'model_fallback', { failed_model: 'a/x', next_model: 'b/y', reason: 'provider_timeout' }),
    ]} />);
    expect(screen.getByText('3 memories used')).toBeTruthy();
    expect(screen.getByText(/a\/x → b\/y/)).toBeTruthy();
  });

  it('shows which orchestration agent is working, failed contributions and a partial result', () => {
    render(<ExecutionTimeline {...props} events={[
      ev(1, 'agent_started', { agent_id: 'research_agent', agent_name: 'Research Agent', position: 1, total: 2 }),
      ev(2, 'execution_contribution', { agent_id: 'research_agent', agent_name: 'Research Agent', contribution: null, error: 'provider down' }),
      ev(3, 'execution_completed', { partial: true, failed_agent_ids: ['research_agent'], degraded: ['synthesis_failed'] }),
    ]} />);
    expect(screen.getByText('Research Agent (1/2)')).toBeTruthy();
    expect(screen.getByText('Research Agent failed: provider down')).toBeTruthy();
    const status = screen.getByRole('status');
    expect(status.textContent).toContain('failed agents: research_agent');
    expect(status.textContent).toContain('final synthesis failed');
  });
});

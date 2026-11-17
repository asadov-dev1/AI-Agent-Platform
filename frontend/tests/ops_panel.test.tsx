import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const calls: Array<{ path: string; method: string; json?: unknown }> = [];

const SUMMARY = {
  generated_at: '2026-11-17T00:00:00Z',
  release: { version: '1.2.3', commit: 'abc123', environment: 'production' },
  database: { connections: 5, max_connections: 100 },
  database_pool: { available: true },
  redis: { error: 'ConnectionError' },
  queues: { depths: { default: 3, sandbox: 0 }, total: 3 },
  workers: { count: 0, by_queue: {}, processes: [] },
  executions: {}, outbox: {}, jobs: {}, sandbox: {}, browser: {}, billing: {}, resources: {},
  backup: { configured: false },
  circuits: [],
  alerts_firing: { info: 0, warn: 1, page: 0 },
};
const ALERT = { id: 7, rule: 'queue_depth', severity: 'warn', status: 'firing', value: '500', threshold: '100',
  summary: 'Queue backlog', first_fired_at: '2026-11-17T00:00:00Z', last_seen_at: '2026-11-17T00:00:00Z',
  resolved_at: null, acknowledged_at: null };

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async (path: string, init?: RequestInit & { json?: unknown }) => {
      const method = init?.method ?? 'GET';
      calls.push({ path, method, json: init?.json });
      if (path === '/api/v1/admin/ops/summary') return SUMMARY;
      if (path.startsWith('/api/v1/admin/ops/alerts?')) return [ALERT];
      if (path === '/api/v1/admin/ops/alert-rules') return [];
      if (path.endsWith('/acknowledge')) return { ...ALERT, acknowledged_at: '2026-11-17T00:01:00Z' };
      return {};
    },
  }),
}));

import { OpsPanel } from '@/components/platform/ops-panel';

afterEach(() => { cleanup(); calls.length = 0; });

describe('OpsPanel', () => {
  it('shows failed sections as unavailable, unconfigured backups and missing workers honestly', async () => {
    render(<OpsPanel canWrite={false} />);
    await waitFor(() => expect(screen.getByText(/Release 1.2.3/)).toBeTruthy());
    expect(screen.getByText('unavailable: ConnectionError')).toBeTruthy();
    expect(screen.getByText('not configured')).toBeTruthy();
    expect(screen.getByText(/No live workers/)).toBeTruthy();
    expect(screen.getByText('default: 3')).toBeTruthy();
    await waitFor(() => expect(screen.getByText('Queue backlog')).toBeTruthy());
    // Read-only admins get no controls.
    expect(screen.queryByText('Acknowledge')).toBeNull();
    expect(screen.queryByText('Evaluate alerts now')).toBeNull();
  });

  it('lets ops writers acknowledge alerts', async () => {
    render(<OpsPanel canWrite />);
    await waitFor(() => expect(screen.getByText('Acknowledge')).toBeTruthy());
    fireEvent.click(screen.getByText('Acknowledge'));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.path === '/api/v1/admin/ops/alerts/7/acknowledge')).toBe(true));
  });
});

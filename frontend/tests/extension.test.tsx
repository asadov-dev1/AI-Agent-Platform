import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const calls: Array<{ path: string; method: string; body: unknown }> = [];
const CONNECTION = {
  id: 4, browser: 'chrome', device_name: 'Work laptop', extension_version: '1.0.0',
  permissions: { actions: ['summarize', 'research'], page_content: false }, domain_rules: { 'bank.example': 'block' },
  status: 'active', action_count: 3, last_used_at: null, created_at: '2026-11-17T10:00:00Z', revoked_at: null, key_expires_at: null,
};
vi.mock('next/navigation', () => ({ useSearchParams: () => new URLSearchParams('code=abcd-2345') }));
vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async (path: string, init?: { method?: string; json?: unknown }) => {
      const method = init?.method ?? 'GET';
      calls.push({ path, method, body: init?.json });
      if (path.startsWith('/api/v1/extension/pairing/') && method === 'GET') {
        return { browser: 'firefox', device_name: 'Home PC', extension_version: '1.0.0', expires_at: '2026-11-17T10:10:00Z', requested_from_ip: '203.0.113.5' };
      }
      if (path === '/api/v1/extension/connections') return [CONNECTION];
      if (path.endsWith('/activity?limit=50')) {
        return [{ id: 2, action: 'extension.action', outcome: 'success', details: { action: 'save_memory', host: 'news.example.com' }, created_at: '2026-11-17T10:05:00Z' },
          { id: 1, action: 'extension.action_denied', outcome: 'denied', details: { reason: 'domain_blocked', host: 'bank.example' }, created_at: '2026-11-17T10:04:00Z' }];
      }
      if (method === 'PATCH') return { ...CONNECTION };
      return { status: 'approved' };
    },
    getAccessToken: () => 'tok',
    refreshSession: async () => undefined,
  }),
}));

import { ExtensionConnect } from '@/components/platform/extension-connect';
import { ExtensionPanel } from '@/components/platform/extension-panel';
import * as api from '@/lib/api/extension';
import type { AuthenticatedRequest } from '@/lib/api/client';

afterEach(() => { cleanup(); calls.length = 0; });

describe('extension API client', () => {
  it('uses the documented endpoints and verbs', async () => {
    const seen: string[] = [];
    const r = (async (p: string, init?: RequestInit) => { seen.push(`${init?.method ?? 'GET'} ${p}`); }) as unknown as AuthenticatedRequest;
    await api.describePairing(r, 'ABCD-2345');
    await api.decidePairing(r, 'ABCD-2345', { approve: true });
    await api.listConnections(r);
    await api.updateConnection(r, 4, { page_content: true });
    await api.revokeConnection(r, 4);
    await api.listActivity(r, 4);
    expect(seen).toEqual([
      'GET /api/v1/extension/pairing/ABCD-2345', 'POST /api/v1/extension/pairing/ABCD-2345/decision', 'GET /api/v1/extension/connections',
      'PATCH /api/v1/extension/connections/4', 'DELETE /api/v1/extension/connections/4', 'GET /api/v1/extension/connections/4/activity?limit=50',
    ]);
  });

  it('describes activity without any page content', () => {
    expect(api.describeActivity({ id: 1, action: 'extension.action', outcome: 'success', created_at: 'x', details: { action: 'send_project', host: 'a.com' } }))
      .toBe('Action sent: send project from a.com');
    expect(api.describeActivity({ id: 2, action: 'extension.action_denied', outcome: 'denied', created_at: 'x', details: { reason: 'domain_blocked', host: 'b.com' } }))
      .toBe('Action refused: domain blocked (b.com)');
  });
});

describe('pairing approval screen', () => {
  it('shows the code and device, and approves with exactly the chosen permissions', async () => {
    render(<ExtensionConnect />);
    expect((await screen.findByTestId('pairing-code')).textContent).toBe('ABCD-2345');
    expect(screen.getByText(/firefox extension/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText(/Research/i, { selector: 'input' }));
    fireEvent.click(screen.getByLabelText(/whole-page text/i));
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    expect(await screen.findByText(/Approved\. You can return/)).toBeTruthy();
    const decision = calls.find((c) => c.path.endsWith('/decision'));
    expect(decision?.method).toBe('POST');
    const body = decision?.body as { approve: boolean; actions: string[]; page_content: boolean };
    expect(body.approve).toBe(true);
    expect(body.page_content).toBe(true);
    expect(body.actions).not.toContain('research');
    expect(body.actions).not.toContain('ask');
    expect(body.actions).toContain('summarize');
  });

  it('can deny', async () => {
    render(<ExtensionConnect />);
    fireEvent.click(await screen.findByRole('button', { name: 'Deny' }));
    expect(await screen.findByText(/The request was denied/)).toBeTruthy();
    expect((calls.find((c) => c.path.endsWith('/decision'))?.body as { approve: boolean }).approve).toBe(false);
  });
});

describe('connection management', () => {
  it('lists connections, edits permissions and rules, shows audit history, and revokes', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<ExtensionPanel />);
    expect(await screen.findByText('Work laptop (chrome)')).toBeTruthy();
    expect(screen.getByText('bank.example')).toBeTruthy();

    fireEvent.click(screen.getByLabelText(/Explain selected text/i));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect((calls.find((c) => c.method === 'PATCH')?.body as { actions: string[] }).actions).toEqual(['summarize', 'research', 'explain']);

    fireEvent.change(screen.getByPlaceholderText('example.com'), { target: { value: 'news.example' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add rule' }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PATCH').length).toBe(2));
    expect((calls.filter((c) => c.method === 'PATCH')[1].body as { domain_rules: Record<string, string> }).domain_rules)
      .toEqual({ 'bank.example': 'block', 'news.example': 'block' });

    fireEvent.click(screen.getByRole('button', { name: 'Show activity' }));
    expect(await screen.findByText(/Action sent: save memory from news.example.com/)).toBeTruthy();
    expect(screen.getByText(/Action refused: domain blocked \(bank.example\)/)).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Revoke access' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.path === '/api/v1/extension/connections/4')).toBe(true));
  });
});

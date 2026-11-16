import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const calls: Array<{ path: string; method: string }> = [];
vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async (path: string, init?: RequestInit) => {
      const method = init?.method ?? 'GET';
      calls.push({ path, method });
      if (path === '/api/v1/developer/scopes') return [{ scope: 'agents:read', description: 'Agents (read)' }];
      if (path === '/api/v1/developer/keys' && method === 'POST') {
        return { id: 1, name: 'ci', key_prefix: 'aap_ab12cd34', scopes: ['agents:read'], rate_limit_per_minute: 120,
          expires_at: null, last_used_at: null, revoked_at: null, rotated_from_id: null, created_at: 'x', status: 'active',
          key: 'aap_ab12cd34_SECRETVALUE' };
      }
      return [];
    },
    getAccessToken: () => 'tok',
    refreshSession: async () => undefined,
  }),
}));

import { groupEndpoints } from '@/components/platform/developer-docs';
import { DeveloperKeys } from '@/components/platform/developer-keys';
import type { AuthenticatedRequest } from '@/lib/api/client';
import * as api from '@/lib/api/developer';

afterEach(() => { cleanup(); calls.length = 0; });

describe('developer API client', () => {
  it('uses the documented endpoints and verbs', async () => {
    const seen: string[] = [];
    const r = (async (p: string, init?: RequestInit) => { seen.push(`${init?.method ?? 'GET'} ${p}`); }) as unknown as AuthenticatedRequest;
    await api.rotateKey(r, 4, 2);
    await api.revokeKey(r, 4);
    await api.testWebhook(r, 9);
    await api.redeliver(r, 9, 3);
    await api.listDeliveries(r, 9, 'failed');
    expect(seen).toEqual([
      'POST /api/v1/developer/keys/4/rotate', 'DELETE /api/v1/developer/keys/4',
      'POST /api/v1/developer/webhooks/9/test', 'POST /api/v1/developer/webhooks/9/deliveries/3/redeliver',
      'GET /api/v1/developer/webhooks/9/deliveries?limit=50&status=failed',
    ]);
  });
});

describe('endpoint reference', () => {
  it('groups operations by resource with their scopes', () => {
    const groups = groupEndpoints({
      info: { title: 't', version: 'v1', description: '' },
      paths: {
        '/api/v1/conversations': { get: { 'x-required-scope': 'conversations:read' }, post: { 'x-required-scope': 'conversations:write' } },
        '/api/v1/public/me': { get: { 'x-required-scope': null } },
      },
    });
    expect(groups.map((g) => g.resource)).toEqual(['conversations', 'public']);
    expect(groups[0].rows.map((r) => `${r.method}:${r.scope}`)).toEqual(['GET:conversations:read', 'POST:conversations:write']);
  });
});

describe('API key creation', () => {
  it('requires a scope, then shows the secret once and can dismiss it', async () => {
    render(<DeveloperKeys />);
    fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'ci' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/at least one scope/);
    expect(calls.some((c) => c.method === 'POST')).toBe(false);

    fireEvent.click(await screen.findByLabelText(/agents:read/));
    fireEvent.click(screen.getByRole('button', { name: 'Create key' }));
    expect((await screen.findByTestId('revealed-secret')).textContent).toBe('aap_ab12cd34_SECRETVALUE');
    fireEvent.click(screen.getByRole('button', { name: 'I have saved it' }));
    await waitFor(() => expect(screen.queryByTestId('revealed-secret')).toBeNull());
  });
});

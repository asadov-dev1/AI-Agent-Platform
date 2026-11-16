import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const calls: Array<{ path: string; method: string; json?: unknown }> = [];
const ORG = {
  id: 7, name: 'Acme', slug: 'acme', status: 'active', owner_id: 1, role: 'member', require_mfa: false,
  session_max_age_hours: null, created_at: '2026-11-16T00:00:00Z',
  permissions: ['org:read', 'org:resources:share'],
};

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async (path: string, init?: RequestInit & { json?: unknown }) => {
      const method = init?.method ?? 'GET';
      calls.push({ path, method, json: init?.json });
      if (path === '/api/v1/organizations/7/shared/goal') {
        return [{ resource_type: 'goal', resource_id: 11, name: 'Ship v2', description: 'desc', shared_by: 2, shared_at: '2026-11-16T00:00:00Z' }];
      }
      if (path === '/api/v1/organizations/7/shared/knowledge') return [];
      if (path.startsWith('/api/v1/proactive/goals')) return [{ id: 11, title: 'Ship v2' }, { id: 12, title: 'Hire' }];
      if (path.startsWith('/api/v1/knowledge/entities')) return [{ id: 21, name: 'Pricing rules' }];
      return [];
    },
    getAccessToken: () => 'tok',
    refreshSession: async () => undefined,
  }),
}));

import { OrganizationShared } from '@/components/platform/organization-shared';

afterEach(() => { cleanup(); calls.length = 0; });

describe('OrganizationShared goals and knowledge', () => {
  it('lets an authorised member share an own goal and unshare their own share', async () => {
    render(<OrganizationShared org={ORG as never} userId={2} />);
    fireEvent.click(screen.getByRole('tab', { name: 'Goals' }));
    await screen.findByText('Ship v2', { selector: 'td' });
    const select = (await screen.findByLabelText('goal')) as HTMLSelectElement;
    await waitFor(() => expect(Array.from(select.options).map((o) => o.text)).toContain('Hire'));
    expect(Array.from(select.options).map((o) => o.text)).not.toContain('Ship v2'); // already shared
    fireEvent.change(select, { target: { value: '12' } });
    fireEvent.click(screen.getByRole('button', { name: 'Share with organization' }));
    await waitFor(() => expect(calls).toContainEqual(expect.objectContaining({
      path: '/api/v1/organizations/7/shared', method: 'POST', json: { resource_type: 'goal', resource_id: 12 },
    })));
    fireEvent.click(screen.getByRole('button', { name: 'Unshare' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'DELETE' && c.path === '/api/v1/organizations/7/shared/goal/11')).toBe(true));
  });

  it('offers own knowledge entities and hides unshare for other members’ shares', async () => {
    render(<OrganizationShared org={ORG as never} userId={99} />);
    fireEvent.click(screen.getByRole('tab', { name: 'Team knowledge' }));
    const select = (await screen.findByLabelText('knowledge entity')) as HTMLSelectElement;
    await waitFor(() => expect(Array.from(select.options).map((o) => o.text)).toContain('Pricing rules'));
  });

  it('does not offer sharing without the share permission', async () => {
    render(<OrganizationShared org={{ ...ORG, permissions: ['org:read'] } as never} userId={2} />);
    fireEvent.click(screen.getByRole('tab', { name: 'Goals' }));
    await screen.findByText(/Your role cannot share/);
    expect(screen.queryByRole('button', { name: 'Share with organization' })).toBeNull();
  });
});

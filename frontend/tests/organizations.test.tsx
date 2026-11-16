import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const calls: Array<{ path: string; method: string; json?: unknown }> = [];
const ORG = {
  id: 7, name: 'Acme', slug: 'acme', status: 'active', owner_id: 1, role: 'admin', require_mfa: false,
  session_max_age_hours: null, created_at: '2026-11-16T00:00:00Z',
  permissions: ['org:read', 'org:members:read', 'org:members:invite', 'org:members:role', 'org:members:remove', 'org:content:read', 'org:audit:read'],
};
let mfaEnabled = false;

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async (path: string, init?: RequestInit & { json?: unknown }) => {
      const method = init?.method ?? 'GET';
      calls.push({ path, method, json: init?.json });
      if (path === '/api/v1/organizations' && method === 'GET') return [ORG];
      if (path === '/api/v1/organization-invitations' && method === 'GET') {
        return [{ id: 3, organization_id: 9, organization_name: 'Globex', invitee_user_id: 2, invitee_username: 'me', role: 'member', status: 'pending', expires_at: '2026-11-23T00:00:00Z', created_at: 'x' }];
      }
      if (path === '/api/v1/auth/me') return { id: 2, username: 'me', role: 'user', permissions: [], created_at: 'x' };
      if (path.startsWith('/api/v1/organizations/7/members?')) {
        return [
          { user_id: 1, username: 'boss', role: 'owner', joined_at: 'x' },
          { user_id: 2, username: 'me', role: 'admin', joined_at: 'x' },
          { user_id: 5, username: 'dev', role: 'developer', joined_at: 'x' },
          { user_id: 6, username: 'peer', role: 'admin', joined_at: 'x' },
        ];
      }
      if (path.startsWith('/api/v1/organizations/7/members-activity')) return [];
      if (path === '/api/v1/organizations/7/invitations' && method === 'GET') return [];
      if (path === '/api/v1/auth/mfa') return { enabled: mfaEnabled, pending_setup: false, recovery_codes_remaining: 10, required_by_organization: false };
      if (path === '/api/v1/auth/mfa/setup') return { secret: 'JBSWY3DPEHPK3PXP', otpauth_uri: 'otpauth://totp/x' };
      if (path === '/api/v1/auth/mfa/enable') { mfaEnabled = true; return { recovery_codes: ['aaaa1111-bbbb2222'] }; }
      if (path === '/api/v1/auth/sessions') return [];
      return [];
    },
    getAccessToken: () => 'tok',
    refreshSession: async () => undefined,
  }),
}));
vi.mock('next/link', () => ({ default: (p: { href: string; children: React.ReactNode }) => <a href={p.href}>{p.children}</a> }));

import { OrganizationPanel } from '@/components/platform/organization-panel';
import { AccountSecurity } from '@/components/platform/account-security';
import type { AuthenticatedRequest } from '@/lib/api/client';
import * as api from '@/lib/api/organizations';

afterEach(() => { cleanup(); calls.length = 0; mfaEnabled = false; });

describe('organizations API client', () => {
  it('uses the documented endpoints and verbs', async () => {
    const seen: string[] = [];
    const r = (async (p: string, init?: RequestInit) => { seen.push(`${init?.method ?? 'GET'} ${p}`); }) as unknown as AuthenticatedRequest;
    await api.changeMemberRole(r, 7, 5, 'viewer');
    await api.transferOwnership(r, 7, 5, 'pw');
    await api.shareResource(r, 7, 'agent', 3);
    await api.cloneSharedWorkflow(r, 7, 4);
    await api.listAudit(r, 7, { outcome: 'denied', action: 'org.x' });
    await api.mfaDisable(r, 'pw', '123456');
    await api.revokeAuthSession(r, 'a/b');
    expect(seen).toEqual([
      'PATCH /api/v1/organizations/7/members/5',
      'POST /api/v1/organizations/7/ownership-transfer',
      'POST /api/v1/organizations/7/shared',
      'POST /api/v1/organizations/7/shared/workflow/4/clone',
      'GET /api/v1/organizations/7/audit?limit=50&action=org.x&outcome=denied',
      'POST /api/v1/auth/mfa/disable',
      'DELETE /api/v1/auth/sessions/a%2Fb',
    ]);
  });

  it('derives UI affordances from the permissions the server returned', () => {
    expect(api.can(ORG as api.Organization, 'org:audit:read')).toBe(true);
    expect(api.can(ORG as api.Organization, 'org:delete')).toBe(false);
  });
});

describe('OrganizationPanel', () => {
  it('shows only the tabs the role permits and lets the user accept an invitation', async () => {
    render(<OrganizationPanel />);
    expect(await screen.findByRole('tab', { name: 'Members' })).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'Audit' })).toBeTruthy();
    // No quota/sso permissions in this role: those tabs are not offered.
    expect(screen.queryByRole('tab', { name: 'Usage & quota' })).toBeNull();
    expect(screen.queryByRole('tab', { name: 'Single sign-on' })).toBeNull();
    // Admins never get a delete control.
    expect(screen.queryByText('Delete organization')).toBeNull();

    fireEvent.click(await screen.findByRole('button', { name: 'Accept' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.path === '/api/v1/organization-invitations/3/accept')).toBe(true));
  });

  it('offers role changes only for members the actor outranks', async () => {
    render(<OrganizationPanel />);
    fireEvent.click(await screen.findByRole('tab', { name: 'Members' }));
    expect(await screen.findByLabelText('Role of dev')).toBeTruthy();
    expect(screen.queryByLabelText('Role of peer')).toBeNull(); // equal rank
    expect(screen.queryByLabelText('Role of boss')).toBeNull(); // owner
    fireEvent.change(screen.getByLabelText('Role of dev'), { target: { value: 'viewer' } });
    await waitFor(() => expect(calls.find((c) => c.method === 'PATCH')?.json).toEqual({ role: 'viewer' }));
  });
});

describe('AccountSecurity', () => {
  it('walks through MFA enrolment and shows recovery codes once', async () => {
    render(<AccountSecurity />);
    fireEvent.click(await screen.findByRole('button', { name: 'Set up authenticator app' }));
    expect((await screen.findByTestId('mfa-secret')).textContent).toBe('JBSWY3DPEHPK3PXP');
    fireEvent.change(screen.getByLabelText('Verification code'), { target: { value: '123456' } });
    fireEvent.click(screen.getByRole('button', { name: 'Enable' }));
    expect((await screen.findByTestId('recovery-codes')).textContent).toContain('aaaa1111-bbbb2222');
    expect(calls.find((c) => c.path === '/api/v1/auth/mfa/enable')?.json).toEqual({ code: '123456' });
    fireEvent.click(screen.getByRole('button', { name: 'I have saved them' }));
    expect(screen.queryByTestId('recovery-codes')).toBeNull();
  });
});

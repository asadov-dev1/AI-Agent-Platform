import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const calls: Array<{ path: string; method: string; body?: unknown }> = [];
vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async (path: string, init?: RequestInit & { json?: unknown }) => {
      const method = init?.method ?? 'GET';
      calls.push({ path, method, body: init?.json });
      if (path.startsWith('/api/v1/workspaces?')) {
        return [{ id: 7, name: 'Team', description: null, owner_id: 1, created_at: 'x', updated_at: 'x', member_role: 'owner' }];
      }
      if (path === '/api/v1/workspaces/7/members') return [{ user_id: 1, username: 'alice', role: 'owner', created_at: 'x' }];
      if (path.startsWith('/api/v1/projects?workspace_id=7&limit')) {
        return [{ id: 3, workspace_id: 7, name: 'Launch', description: 'Q4', owner_id: 1, created_at: 'x', updated_at: 'x', member_role: 'owner' }];
      }
      if (path.startsWith('/api/v1/projects?workspace_id=7') && method === 'POST') {
        return { id: 4, workspace_id: 7, name: 'New', description: null, owner_id: 1, created_at: 'x', updated_at: 'x', member_role: 'owner' };
      }
      return [];
    },
  }),
}));

import { parseSelection, WorkspaceProjectProvider } from '@/components/providers/workspace-project-provider';
import { MarketplacePanel } from '@/components/platform/marketplace-panel';
import { WorkspacesPanel } from '@/components/platform/workspaces-panel';

afterEach(() => { cleanup(); calls.length = 0; window.sessionStorage.clear(); });

describe('workspace selection persistence', () => {
  it('rejects malformed stored ids', () => {
    expect(parseSelection('{"w":5,"p":-1}')).toEqual({ w: 5, p: null });
    expect(parseSelection('not json')).toEqual({ w: null, p: null });
    expect(parseSelection('{"w":"5"}')).toEqual({ w: null, p: null });
  });
});

describe('WorkspacesPanel', () => {
  it('lists workspaces, projects and members, and creates a project in the selected workspace', async () => {
    render(<WorkspaceProjectProvider><WorkspacesPanel /></WorkspaceProjectProvider>);
    expect(await screen.findByText('Launch')).toBeTruthy();
    expect(await screen.findByText('alice')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('New project name'), { target: { value: 'New' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create project' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST' && c.path === '/api/v1/projects?workspace_id=7')).toBe(true));
    await waitFor(() => expect(parseSelection(window.sessionStorage.getItem('aap.selection.v1')).p).toBe(4));
  });

  it('does not offer removing the owner', async () => {
    render(<WorkspaceProjectProvider><WorkspacesPanel /></WorkspaceProjectProvider>);
    await screen.findByText('alice');
    expect(screen.queryByRole('button', { name: 'Remove alice' })).toBeNull();
  });
});

describe('MarketplacePanel', () => {
  it('renders as a top-level page backed by the marketplace API', async () => {
    render(<MarketplacePanel />);
    expect(screen.getByRole('heading', { level: 1, name: 'Marketplace' })).toBeTruthy();
    await waitFor(() => expect(calls.some((c) => c.path.startsWith('/api/v1/marketplace/listings?'))).toBe(true));
    expect(calls.some((c) => c.path === '/api/v1/marketplace/installs')).toBe(true);
  });
});

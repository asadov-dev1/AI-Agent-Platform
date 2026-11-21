import { act, cleanup, render, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

// Server state the mocked API serves; tests mutate it to simulate items
// created elsewhere (the /workspaces page) after the switcher has loaded.
let workspaces: Array<{ id: number; name: string }> = [];
let projects: Array<{ id: number; name: string; workspace_id: number }> = [];
const calls: string[] = [];
vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async (path: string) => {
      calls.push(path);
      if (path.startsWith('/api/v1/projects')) return projects;
      if (path.startsWith('/api/v1/workspaces')) return workspaces;
      return [];
    },
  }),
}));

import { WorkspaceSwitcher } from '@/components/layout/workspace-switcher';
import { WorkspaceProjectProvider, useWorkspaceProject } from '@/components/providers/workspace-project-provider';

let api: ReturnType<typeof useWorkspaceProject> | null = null;
function Probe(): null {
  const value = useWorkspaceProject();
  React.useEffect(() => { api = value; }, [value]);
  return null;
}

function mount() {
  return render(<WorkspaceProjectProvider><WorkspaceSwitcher /><Probe /></WorkspaceProjectProvider>);
}
const stored = () => JSON.parse(window.sessionStorage.getItem('aap.selection.v1') ?? '{}');

afterEach(() => { cleanup(); window.sessionStorage.clear(); workspaces = []; projects = []; calls.length = 0; api = null; });

describe('WorkspaceSwitcher selection', () => {
  it('keeps a project selected elsewhere that its list predates', async () => {
    workspaces = [{ id: 1, name: 'A' }];
    mount();
    await waitFor(() => expect(stored().w).toBe(1));
    await waitFor(() => expect(calls.some((c) => c.startsWith('/api/v1/projects'))).toBe(true));
    projects = [{ id: 9, name: 'New', workspace_id: 1 }]; // created on /workspaces
    act(() => { api!.setSelectedProjectId(9); });
    await waitFor(() => expect(calls.filter((c) => c.startsWith('/api/v1/projects')).length).toBeGreaterThan(1));
    await new Promise((r) => setTimeout(r, 50));
    expect(stored()).toEqual({ w: 1, p: 9 });
  });

  it('keeps a newly created workspace instead of resetting to the first', async () => {
    workspaces = [{ id: 1, name: 'A' }];
    mount();
    await waitFor(() => expect(stored().w).toBe(1));
    workspaces = [{ id: 1, name: 'A' }, { id: 2, name: 'B' }];
    act(() => { api!.setSelectedWorkspaceId(2); });
    await waitFor(() => expect(calls.filter((c) => c.startsWith('/api/v1/workspaces')).length).toBeGreaterThan(1));
    await new Promise((r) => setTimeout(r, 50));
    expect(stored().w).toBe(2);
  });

  it('still drops a foreign project id after one confirming refetch', async () => {
    workspaces = [{ id: 1, name: 'A' }];
    projects = [{ id: 3, name: 'Mine', workspace_id: 1 }];
    window.sessionStorage.setItem('aap.selection.v1', JSON.stringify({ w: 1, p: 777 }));
    mount();
    await waitFor(() => expect(stored().p).toBeNull());
    expect(stored().w).toBe(1);
  });

  it('still replaces a foreign workspace id with the first own workspace', async () => {
    workspaces = [{ id: 1, name: 'A' }];
    window.sessionStorage.setItem('aap.selection.v1', JSON.stringify({ w: 555, p: null }));
    mount();
    await waitFor(() => expect(stored().w).toBe(1));
  });
});

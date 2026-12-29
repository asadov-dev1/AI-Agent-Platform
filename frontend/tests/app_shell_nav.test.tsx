import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

let permissions: string[] = [];
vi.mock('next/navigation', () => ({ usePathname: () => '/marketplace', useRouter: () => ({ push: vi.fn() }) }));
vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    status: 'authenticated',
    isAuthenticated: true,
    logout: async () => undefined,
    requestAuthenticated: async (path: string) => {
      if (path === '/api/v1/auth/me') return { permissions, role: 'user' };
      if (path.includes('unread')) return { unread: 3 };
      if (path.startsWith('/api/v1/workspaces')) return [];
      return [];
    },
  }),
}));

import { AppShell } from '@/components/layout/app-shell';
import { NAV_GROUPS, currentLabel, isActive, visibleGroups } from '@/components/layout/nav-config';
import { WorkspaceProjectProvider } from '@/components/providers/workspace-project-provider';

afterEach(() => { cleanup(); permissions = []; });

describe('nav config', () => {
  it('has every route exactly once and matches sub-paths only on a segment boundary', () => {
    const hrefs = NAV_GROUPS.flatMap((g) => g.items.map((i) => i.href));
    expect(new Set(hrefs).size).toBe(hrefs.length);
    expect(hrefs).toEqual(expect.arrayContaining(['/marketplace', '/workspaces', '/chat', '/approvals', '/integrations']));
    expect(currentLabel('/approvals')).toBe('Approvals');
    expect(currentLabel('/integrations/callback')).toBe('Integrations');
    expect(isActive('/chat/12', '/chat')).toBe(true);
    expect(isActive('/code', '/c')).toBe(false);
    expect(currentLabel('/workspaces')).toBe('Workspaces & projects');
  });

  it('hides permission-gated entries without the permission', () => {
    const labels = (p: string[]) => visibleGroups(p).flatMap((g) => g.items.map((i) => i.label));
    expect(labels([])).not.toContain('Admin');
    expect(labels(['admin:system:read'])).toContain('Admin');
  });
});

describe('AppShell', () => {
  const renderShell = () => render(<WorkspaceProjectProvider><AppShell><p>page body</p></AppShell></WorkspaceProjectProvider>);

  it('renders grouped navigation with the current page marked and a skip link', async () => {
    renderShell();
    const rail = screen.getByRole('complementary', { name: 'Primary' });
    const current = within(rail).getByRole('link', { name: 'Marketplace' });
    expect(current.getAttribute('aria-current')).toBe('page');
    expect(within(rail).getByRole('heading', { name: 'Workspace' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Skip to content' }).getAttribute('href')).toBe('#main-content');
    expect(await screen.findByRole('link', { name: 'Notifications, 3 unread' })).toBeTruthy();
  });

  it('opens the mobile drawer as a modal dialog, closes on Escape and returns focus', () => {
    renderShell();
    const button = screen.getByRole('button', { name: 'Open navigation' });
    fireEvent.click(button);
    const dialog = screen.getByRole('dialog', { name: 'Navigation' });
    expect(dialog.getAttribute('aria-modal')).toBe('true');
    expect(document.body.style.overflow).toBe('hidden');
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(document.activeElement).toBe(button);
    expect(document.body.style.overflow).toBe('');
  });

  it('does not steal focus on first render', () => {
    renderShell();
    expect(document.activeElement).toBe(document.body);
  });
});

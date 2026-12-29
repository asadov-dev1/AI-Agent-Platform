import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

type Note = {
  id: number; kind: string; title: string; body: string;
  resource_type: string | null; resource_id: number | null;
  read_at: string | null; created_at: string;
};

let notifications: Note[] = [];
let requests: Array<{ path: string; init?: RequestInit & { json?: unknown } }> = [];

beforeEach(() => {
  requests = [];
  notifications = [
    {
      id: 12, kind: 'org.invitation', title: 'Acme invited you',
      body: 'You were invited to join Acme as member.', resource_type: 'organization_invitation',
      resource_id: 5, read_at: null, created_at: '2026-12-03T00:00:00Z',
    },
    {
      id: 11, kind: 'tool_operation.uncertain', title: 'Check action',
      body: 'Outcome uncertain.', resource_type: 'tool_operation', resource_id: 42,
      read_at: '2026-12-02T00:00:00Z', created_at: '2026-12-02T00:00:00Z',
    },
  ];
});

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async <T,>(path: string, init?: RequestInit & { json?: unknown }): Promise<T> => {
      requests.push({ path, init });
      if (path.startsWith('/api/v1/notifications')) {
        const single = path.match(/^\/api\/v1\/notifications\/(\d+)\/read$/);
        if (init?.method === 'POST' && single) {
          const id = Number(single[1]);
          notifications = notifications.map((n) => (n.id === id ? { ...n, read_at: '2026-12-03T01:00:00Z' } : n));
          return { unread: 0 } as T;
        }
        if (init?.method === 'POST' && path === '/api/v1/notifications/read-all') {
          notifications = notifications.map((n) => (n.read_at ? n : { ...n, read_at: '2026-12-03T01:00:00Z' }));
          return { unread: 0 } as T;
        }
        return notifications as T;
      }
      if (path.startsWith('/api/v1/approvals')) return [] as T;
      return [] as T;
    },
  }),
}));

import { NotificationsPanel } from '@/components/platform/notifications-panel';

afterEach(() => { cleanup(); });

describe('NotificationsPanel', () => {
  it('links organization invitations to Organizations and keeps operation links', async () => {
    render(<NotificationsPanel />);
    expect(await screen.findByText('Acme invited you')).toBeTruthy();
    const invite = screen.getByRole('link', { name: "Taklifni ko'rish" });
    expect(invite.getAttribute('href')).toBe('/organizations');
    const action = screen.getByRole('link', { name: "Bu amalni ko'rib chiqish" });
    expect(action.getAttribute('href')).toBe('/operations#op-42');
  });

  it('reloads the feed after marking an invitation notification read', async () => {
    render(<NotificationsPanel />);
    expect(await screen.findByText('Acme invited you')).toBeTruthy();
    const mark = screen.getByRole('button', { name: "O'qilgan qilish" });
    fireEvent.click(mark);
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: "O'qilgan qilish" })).toBeNull();
    });
    expect(requests.some((r) => r.path === '/api/v1/notifications/12/read' && r.init?.method === 'POST')).toBe(true);
    const links = screen.getAllByRole('link', { name: "Taklifni ko'rish" });
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute('href')).toBe('/organizations');
  });
});

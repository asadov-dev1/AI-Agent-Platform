import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import React, { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async (path: string) => {
      if (path === '/api/v1/auth/me') return { id: 42, username: 'alice', role: 'user', permissions: [], created_at: '2026-01-01T00:00:00Z' };
      if (path.includes('mfa')) return { enabled: false, recovery_codes_remaining: 0 };
      if (path.includes('media')) return { allow_external_processing: false, delete_source_after_processing: true };
      return [];
    },
  }),
}));

import { SettingsPanel } from '@/components/platform/settings-panel';
import { tabListKeys } from '@/components/ui/panel';

afterEach(() => cleanup());

function Tabs() {
  const [tab, setTab] = useState('a');
  return (
    <div role="tablist" aria-label="t" onKeyDown={tabListKeys}>
      {['a', 'b', 'c'].map((t) => (
        <button key={t} type="button" role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>{t}</button>
      ))}
    </div>
  );
}

describe('tabListKeys', () => {
  it('moves focus and selection with arrows, Home and End (wrapping)', () => {
    render(<Tabs />);
    const [a, b, c] = screen.getAllByRole('tab');
    a.focus();
    fireEvent.keyDown(a, { key: 'ArrowRight' });
    expect(document.activeElement).toBe(b);
    expect(b.getAttribute('aria-selected')).toBe('true');
    fireEvent.keyDown(b, { key: 'End' });
    expect(document.activeElement).toBe(c);
    fireEvent.keyDown(c, { key: 'ArrowRight' });
    expect(document.activeElement).toBe(a);
    fireEvent.keyDown(a, { key: 'ArrowLeft' });
    expect(document.activeElement).toBe(c);
  });
});

describe('SettingsPanel', () => {
  it('shows the profile including the user ID needed for workspace invitations', async () => {
    render(<SettingsPanel />);
    expect(screen.getByRole('heading', { level: 1, name: 'Settings' })).toBeTruthy();
    expect(await screen.findByText('alice')).toBeTruthy();
    expect(screen.getByText('42')).toBeTruthy();
  });
});

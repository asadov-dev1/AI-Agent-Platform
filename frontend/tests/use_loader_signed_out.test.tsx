import { cleanup, render, screen } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const auth = vi.hoisted(() => ({ status: 'authenticated' as string, isAuthenticated: true }));
vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({ ...auth, requestAuthenticated: async () => 'data' }),
}));

import { SIGNED_OUT_MESSAGE, useLoader } from '@/lib/use-loader';

function View({ load }: { load: () => Promise<string> }) {
  const s = useLoader(() => load(), []);
  return <div>{s.loading ? 'Loading' : s.error ?? s.data}</div>;
}

afterEach(() => { cleanup(); auth.status = 'authenticated'; auth.isAuthenticated = true; });

describe('useLoader after the session ends', () => {
  it('reports the ended session instead of loading forever, and never calls the API', async () => {
    auth.status = 'unauthenticated';
    auth.isAuthenticated = false;
    const load = vi.fn(async () => 'secret data');
    render(<View load={load} />);
    expect(await screen.findByText(SIGNED_OUT_MESSAGE)).toBeTruthy();
    expect(load).not.toHaveBeenCalled();
  });

  it('keeps showing the loading state while the session is still being restored', async () => {
    auth.status = 'loading';
    auth.isAuthenticated = false;
    render(<View load={vi.fn(async () => 'x')} />);
    expect(screen.getByText('Loading')).toBeTruthy();
  });

  it('loads normally when authenticated', async () => {
    render(<View load={vi.fn(async () => 'hello')} />);
    expect(await screen.findByText('hello')).toBeTruthy();
  });
});

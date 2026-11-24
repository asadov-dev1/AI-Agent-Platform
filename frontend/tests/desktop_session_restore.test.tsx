// Desktop/mobile session restore: the web app's half of the contract with the native
// shell's OS-protected storage (clients/desktop/secure-store.js). The bridge here is a
// fake; the point is what the app does with each outcome: restore, rotate, expire,
// clear, unavailable keyring and bridge errors. No token is ever written to
// localStorage and there is no fallback when the bridge is absent or failing.
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const refreshTokenApi = vi.fn<(token: string) => Promise<unknown>>();
const logoutUserApi = vi.fn<() => Promise<undefined>>(async () => undefined);
vi.mock('@/lib/api/auth', () => ({
  refreshToken: (token: string) => refreshTokenApi(token),
  loginUser: vi.fn(), completeSso: vi.fn(), registerUser: vi.fn(),
  logoutUser: () => logoutUserApi(),
}));
vi.mock('@/lib/api/client', () => ({ apiRequest: vi.fn(), ApiClientError: class extends Error {} }));

import { AuthProvider, useAuth } from '@/components/providers/auth-provider';
import {
  ACCESS_TOKEN_STORAGE_KEY, REFRESH_TOKEN_STORAGE_KEY, clearStoredTokens, readNativeRefreshToken, readStoredTokens, storeTokens,
} from '@/lib/auth/session';

type Bridge = NonNullable<Window['aiAgentNative']>;

function installBridge(overrides: Partial<Bridge> = {}) {
  const vault = new Map<string, string>();
  const bridge: Bridge = {
    kind: 'electron', platform: 'linux',
    secureGet: vi.fn(async (k: string) => vault.get(k) ?? null),
    secureSet: vi.fn(async (k: string, v: string) => { vault.set(k, v); }),
    secureRemove: vi.fn(async (k: string) => { vault.delete(k); }),
    ...overrides,
  };
  window.aiAgentNative = bridge;
  return { bridge, vault };
}

function Probe() {
  const auth = useAuth();
  return (
    <div>
      <span data-testid="status">{auth.status}</span>
      <span data-testid="refresh">{auth.refreshToken ?? 'none'}</span>
      <button type="button" onClick={() => void auth.logout()}>logout</button>
    </div>
  );
}
const mount = () => render(<AuthProvider><Probe /></AuthProvider>);
const tokenResponse = (n: number) => ({ access_token: `access-${n}`, refresh_token: `refresh-${n}`, token_type: 'bearer' });
const status = () => screen.getByTestId('status').textContent;

beforeEach(() => { window.sessionStorage.clear(); window.localStorage.clear(); refreshTokenApi.mockReset(); logoutUserApi.mockClear(); });
afterEach(() => { cleanup(); delete window.aiAgentNative; });

function noTokenInWebStorage(...secrets: string[]) {
  const dump = JSON.stringify({ ...window.localStorage });
  for (const s of secrets) expect(dump).not.toContain(s);
}

describe('storing', () => {
  it('keeps only the refresh token in the native vault (not the access token)', async () => {
    const { vault } = installBridge();
    storeTokens({ accessToken: 'access-1', refreshToken: 'refresh-1', tokenType: 'bearer' });
    await waitFor(() => expect(vault.get(REFRESH_TOKEN_STORAGE_KEY)).toBe('refresh-1'));
    expect([...vault.keys()]).toEqual([REFRESH_TOKEN_STORAGE_KEY]);
    noTokenInWebStorage('access-1', 'refresh-1');
  });

  it('a failing vault write (no keyring, permission error) never breaks sign-in and never falls back to web storage', async () => {
    installBridge({ secureSet: vi.fn(async () => { throw new Error('EACCES'); }) });
    expect(() => storeTokens({ accessToken: 'a', refreshToken: 'r', tokenType: 'bearer' })).not.toThrow();
    await Promise.resolve();
    expect(readStoredTokens()?.refreshToken).toBe('r'); // this tab's session still works
    noTokenInWebStorage('"r"');
  });

  it('without a native bridge (plain browser) nothing is persisted beyond the tab session', () => {
    storeTokens({ accessToken: 'a', refreshToken: 'r', tokenType: 'bearer' });
    noTokenInWebStorage('"a"', '"r"');
    expect(window.sessionStorage.getItem(ACCESS_TOKEN_STORAGE_KEY)).toBe('a');
  });
});

describe('restoring at start-up', () => {
  it('exchanges the stored refresh token, becomes authenticated and rotates the stored token', async () => {
    const { vault } = installBridge();
    vault.set(REFRESH_TOKEN_STORAGE_KEY, 'refresh-old');
    refreshTokenApi.mockResolvedValueOnce(tokenResponse(2));
    mount();
    await waitFor(() => expect(status()).toBe('authenticated'));
    expect(refreshTokenApi).toHaveBeenCalledExactlyOnceWith('refresh-old');
    expect(screen.getByTestId('refresh').textContent).toBe('refresh-2');
    await waitFor(() => expect(vault.get(REFRESH_TOKEN_STORAGE_KEY)).toBe('refresh-2'));
  });

  it('an expired or revoked token is rejected by the server: signed out, stored token removed', async () => {
    const { vault, bridge } = installBridge();
    vault.set(REFRESH_TOKEN_STORAGE_KEY, 'refresh-expired');
    refreshTokenApi.mockRejectedValueOnce(new Error('401 authentication_error'));
    mount();
    await waitFor(() => expect(status()).toBe('unauthenticated'));
    expect(bridge.secureRemove).toHaveBeenCalledWith(REFRESH_TOKEN_STORAGE_KEY);
    expect(vault.has(REFRESH_TOKEN_STORAGE_KEY)).toBe(false);
    expect(readStoredTokens()).toBeNull();
  });

  it('a single-use token is not replayed: one exchange per start-up even across re-renders', async () => {
    const { vault } = installBridge();
    vault.set(REFRESH_TOKEN_STORAGE_KEY, 'refresh-old');
    refreshTokenApi.mockResolvedValue(tokenResponse(2));
    const view = mount();
    await waitFor(() => expect(status()).toBe('authenticated'));
    view.rerender(<AuthProvider><Probe /></AuthProvider>);
    expect(refreshTokenApi).toHaveBeenCalledTimes(1);
  });

  it('nothing stored (first launch, or unavailable keyring) starts signed out without calling the server', async () => {
    installBridge();
    mount();
    await waitFor(() => expect(status()).toBe('unauthenticated'));
    expect(refreshTokenApi).not.toHaveBeenCalled();
  });

  it('a vault read that throws (keyring locked, permission denied) starts signed out, no crash, no retry loop', async () => {
    installBridge({ secureGet: vi.fn(async () => { throw new Error('keyring locked'); }) });
    mount();
    await waitFor(() => expect(status()).toBe('unauthenticated'));
    expect(refreshTokenApi).not.toHaveBeenCalled();
    await expect(readNativeRefreshToken()).resolves.toBeNull();
  });

  it('a network failure during restore does not authenticate', async () => {
    const { vault } = installBridge();
    vault.set(REFRESH_TOKEN_STORAGE_KEY, 'refresh-old');
    refreshTokenApi.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    mount();
    await waitFor(() => expect(status()).toBe('unauthenticated'));
  });

  it('in a plain browser (no bridge) there is nothing to restore', async () => {
    mount();
    await waitFor(() => expect(status()).toBe('unauthenticated'));
    expect(refreshTokenApi).not.toHaveBeenCalled();
  });

  it('a live tab session wins: the native token is not read or exchanged', async () => {
    const { bridge } = installBridge();
    window.sessionStorage.setItem(ACCESS_TOKEN_STORAGE_KEY, 'a-live');
    window.sessionStorage.setItem(REFRESH_TOKEN_STORAGE_KEY, 'r-live');
    mount();
    await waitFor(() => expect(status()).toBe('authenticated'));
    expect(bridge.secureGet).not.toHaveBeenCalled();
    expect(refreshTokenApi).not.toHaveBeenCalled();
  });
});

describe('clearing', () => {
  it('logout removes the session from the vault and the tab', async () => {
    const { vault } = installBridge();
    vault.set(REFRESH_TOKEN_STORAGE_KEY, 'refresh-old');
    refreshTokenApi.mockResolvedValueOnce(tokenResponse(2));
    mount();
    await waitFor(() => expect(status()).toBe('authenticated'));
    await act(async () => { screen.getByText('logout').click(); });
    await waitFor(() => expect(status()).toBe('unauthenticated'));
    await waitFor(() => expect(vault.has(REFRESH_TOKEN_STORAGE_KEY)).toBe(false));
    expect(readStoredTokens()).toBeNull();
  });

  it('clearStoredTokens still clears the tab when the vault removal fails', async () => {
    installBridge({ secureRemove: vi.fn(async () => { throw new Error('EACCES'); }) });
    window.sessionStorage.setItem(ACCESS_TOKEN_STORAGE_KEY, 'a');
    window.sessionStorage.setItem(REFRESH_TOKEN_STORAGE_KEY, 'r');
    expect(() => clearStoredTokens()).not.toThrow();
    expect(readStoredTokens()).toBeNull();
  });
});

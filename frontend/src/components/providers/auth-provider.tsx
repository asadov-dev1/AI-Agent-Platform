'use client';

import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
  useEffect,
  type ReactElement,
  type ReactNode,
} from 'react';

import { apiRequest, ApiClientError } from '@/lib/api/client';
import { clearStoredSelection } from '@/components/providers/workspace-project-provider';
import { cachedResponse, clearOfflineCache, isNetworkFailure, rememberResponse } from '@/lib/offline-cache';
import { completeSso, loginUser, logoutUser, refreshToken, registerUser } from '@/lib/api/auth';
import { clearStoredTokens, readNativeRefreshToken, readStoredTokens, storeTokens } from '@/lib/auth/session';
import type { AuthTokens, TokenResponse } from '@/types/api';

type AuthStatus = 'loading' | 'authenticated' | 'unauthenticated';

interface AuthContextValue {
  status: AuthStatus;
  accessToken: string | null;
  refreshToken: string | null;
  tokenType: string | null;
  isAuthenticated: boolean;
  login: (payload: { username: string; password: string; mfa_code?: string }) => Promise<void>;
  ssoLogin: (payload: { code: string; state: string; redirect_uri: string }) => Promise<void>;
  register: (payload: { username: string; password: string }) => Promise<void>;
  logout: () => Promise<void>;
  refreshSession: () => Promise<void>;
  requestAuthenticated: <T>(path: string, init?: RequestInit & { json?: unknown }) => Promise<T>;
  getAccessToken: () => string | null;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function persistAuth(tokens: TokenResponse): AuthTokens {
  const normalized: AuthTokens = {
    accessToken: tokens.access_token,
    refreshToken: tokens.refresh_token,
    tokenType: tokens.token_type ?? 'bearer',
  };

  storeTokens(normalized);
  return normalized;
}

export function AuthProvider({ children }: { children: ReactNode }): ReactElement {
  const [tokens, setTokens] = useState<AuthTokens | null>(null);
  const [status, setStatus] = useState<AuthStatus>('loading');
  const refreshLockRef = useRef<Promise<void> | null>(null);

  useEffect(() => {
    let cancelled = false;
    const timeoutId = window.setTimeout(async () => {
      let storedTokens = readStoredTokens();
      if (!storedTokens) {
        // Native shells restore the session from OS-protected storage.
        const nativeRefresh = await readNativeRefreshToken();
        if (nativeRefresh) {
          try {
            storedTokens = persistAuth(await refreshToken(nativeRefresh));
          } catch {
            clearStoredTokens();
          }
        }
      }
      if (cancelled) return;
      setTokens(storedTokens);
      setStatus(storedTokens ? 'authenticated' : 'unauthenticated');
    }, 0);

    return () => {
      cancelled = true;
      window.clearTimeout(timeoutId);
    };
  }, []);

  const clearAuth = useCallback(() => {
    clearStoredTokens();
    clearOfflineCache();
    clearStoredSelection();
    setTokens(null);
    setStatus('unauthenticated');
  }, []);

  const refreshSession = useCallback(async () => {
    if (refreshLockRef.current) {
      await refreshLockRef.current;
      return;
    }

    const refreshValue = readStoredTokens()?.refreshToken ?? tokens?.refreshToken ?? null;
    if (!refreshValue) {
      clearAuth();
      throw new Error('Authentication required.');
    }

    refreshLockRef.current = (async () => {
      try {
        const nextTokens = await refreshToken(refreshValue);
        const persisted = persistAuth(nextTokens);
        setTokens(persisted);
        setStatus('authenticated');
      } catch (error) {
        clearAuth();
        throw error;
      } finally {
        refreshLockRef.current = null;
      }
    })();

    await refreshLockRef.current;
  }, [clearAuth, tokens?.refreshToken]);

  const login = useCallback(async (payload: { username: string; password: string; mfa_code?: string }) => {
    const tokenResponse = await loginUser(payload);
    const persisted = persistAuth(tokenResponse);
    setTokens(persisted);
    setStatus('authenticated');
  }, []);

  const ssoLogin = useCallback(async (payload: { code: string; state: string; redirect_uri: string }) => {
    const persisted = persistAuth(await completeSso(payload));
    setTokens(persisted);
    setStatus('authenticated');
  }, []);

  const register = useCallback(async (payload: { username: string; password: string }) => {
    await registerUser(payload);
  }, []);

  const logout = useCallback(async () => {
    if (!tokens?.accessToken) {
      clearAuth();
      return;
    }

    try {
      await logoutUser(tokens.accessToken);
    } finally {
      clearAuth();
    }
  }, [clearAuth, tokens?.accessToken]);

  const getAccessToken = useCallback(() => tokens?.accessToken ?? null, [tokens]);

  const requestAuthenticated = useCallback(
    async <T,>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> => {
      const activeToken = tokens?.accessToken ?? null;
      if (!activeToken) {
        throw new Error('Authentication required.');
      }

      const isRead = (init.method ?? 'GET').toUpperCase() === 'GET';
      try {
        const data = await apiRequest<T>(path, {
          ...init,
          authToken: activeToken,
        });
        if (isRead) rememberResponse(activeToken, path, data);
        return data;
      } catch (error) {
        // Offline read access only: an unreachable network falls back to
        // this user's cached copy; any server answer (incl. 401) does not.
        if (isRead && isNetworkFailure(error)) {
          const cached = cachedResponse<T>(activeToken, path);
          if (cached !== undefined) return cached;
        }
        if (error instanceof ApiClientError && error.status === 401) {
          await refreshSession();
          const refreshedToken = readStoredTokens()?.accessToken ?? null;
          if (!refreshedToken) {
            throw new Error('Your session expired. Please sign in again.');
          }

          return apiRequest<T>(path, {
            ...init,
            authToken: refreshedToken,
          });
        }

        throw error;
      }
    },
    [refreshSession, tokens?.accessToken],
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      accessToken: tokens?.accessToken ?? null,
      refreshToken: tokens?.refreshToken ?? null,
      tokenType: tokens?.tokenType ?? null,
      isAuthenticated: status === 'authenticated' && Boolean(tokens?.accessToken),
      login,
      ssoLogin,
      register,
      logout,
      refreshSession,
      requestAuthenticated,
      getAccessToken,
    }),
    [login, ssoLogin, logout, refreshSession, register, requestAuthenticated, status, tokens, getAccessToken],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);

  if (!context) {
    throw new Error('useAuth must be used inside AuthProvider.');
  }

  return context;
}

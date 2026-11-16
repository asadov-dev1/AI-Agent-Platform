import type { AuthTokens } from '@/types/api';
import { getNativeBridge } from '@/lib/platform/runtime';

export const ACCESS_TOKEN_STORAGE_KEY = 'ai_agent_platform_access_token';
export const REFRESH_TOKEN_STORAGE_KEY = 'ai_agent_platform_refresh_token';
export const TOKEN_TYPE_STORAGE_KEY = 'ai_agent_platform_token_type';

export function readStoredTokens(): AuthTokens | null {
  if (typeof window === 'undefined') {
    return null;
  }

  const accessToken = window.sessionStorage.getItem(ACCESS_TOKEN_STORAGE_KEY);
  const refreshToken = window.sessionStorage.getItem(REFRESH_TOKEN_STORAGE_KEY);
  const tokenType = window.sessionStorage.getItem(TOKEN_TYPE_STORAGE_KEY) ?? 'bearer';

  if (!accessToken || !refreshToken) {
    return null;
  }

  return { accessToken, refreshToken, tokenType };
}

export function storeTokens(tokens: AuthTokens): void {
  if (typeof window === 'undefined') {
    return;
  }

  window.sessionStorage.setItem(ACCESS_TOKEN_STORAGE_KEY, tokens.accessToken);
  window.sessionStorage.setItem(REFRESH_TOKEN_STORAGE_KEY, tokens.refreshToken);
  window.sessionStorage.setItem(TOKEN_TYPE_STORAGE_KEY, tokens.tokenType || 'bearer');
  // Native shells keep only the (rotating) refresh token in OS-protected storage.
  void getNativeBridge()?.secureSet(REFRESH_TOKEN_STORAGE_KEY, tokens.refreshToken).catch(() => undefined);
}

export async function readNativeRefreshToken(): Promise<string | null> {
  try {
    return (await getNativeBridge()?.secureGet(REFRESH_TOKEN_STORAGE_KEY)) ?? null;
  } catch {
    return null;
  }
}

export function clearStoredTokens(): void {
  if (typeof window === 'undefined') {
    return;
  }

  window.sessionStorage.removeItem(ACCESS_TOKEN_STORAGE_KEY);
  window.sessionStorage.removeItem(REFRESH_TOKEN_STORAGE_KEY);
  window.sessionStorage.removeItem(TOKEN_TYPE_STORAGE_KEY);
  void getNativeBridge()?.secureRemove(REFRESH_TOKEN_STORAGE_KEY).catch(() => undefined);
}

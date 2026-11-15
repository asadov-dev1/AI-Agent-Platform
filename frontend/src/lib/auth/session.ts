import type { AuthTokens } from '@/types/api';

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
}

export function clearStoredTokens(): void {
  if (typeof window === 'undefined') {
    return;
  }

  window.sessionStorage.removeItem(ACCESS_TOKEN_STORAGE_KEY);
  window.sessionStorage.removeItem(REFRESH_TOKEN_STORAGE_KEY);
  window.sessionStorage.removeItem(TOKEN_TYPE_STORAGE_KEY);
}

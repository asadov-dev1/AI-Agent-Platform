import { apiRequest } from '@/lib/api/client';
import type { TokenResponse } from '@/types/api';
import { currentDeviceIdentity } from '@/lib/platform/runtime';

export async function registerUser(payload: { username: string; password: string }): Promise<{ user_id: number; username: string }> {
  return apiRequest('/api/v1/auth/register', {
    method: 'POST',
    json: payload,
  });
}

export async function loginUser(payload: { username: string; password: string; mfa_code?: string }): Promise<TokenResponse> {
  return apiRequest('/api/v1/auth/login', {
    method: 'POST',
    json: { ...payload, device: currentDeviceIdentity() },
  });
}

export async function refreshToken(refreshToken: string): Promise<TokenResponse> {
  return apiRequest('/api/v1/auth/refresh', {
    method: 'POST',
    json: { refresh_token: refreshToken },
  });
}

export async function logoutUser(accessToken: string): Promise<void> {
  await apiRequest('/api/v1/auth/logout', {
    method: 'POST',
    authToken: accessToken,
  });
}

/** Starts organization SSO: returns the identity-provider URL to send the browser to. */
export async function startSso(slug: string, redirectUri: string): Promise<{ authorization_url: string; state: string }> {
  return apiRequest(`/api/v1/sso/${encodeURIComponent(slug.trim().toLowerCase())}/start?redirect_uri=${encodeURIComponent(redirectUri)}`);
}

export async function completeSso(payload: { code: string; state: string; redirect_uri: string }): Promise<TokenResponse> {
  return apiRequest('/api/v1/sso/callback', { method: 'POST', json: payload });
}

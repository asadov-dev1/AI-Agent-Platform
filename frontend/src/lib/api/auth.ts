import { apiRequest } from '@/lib/api/client';
import type { TokenResponse } from '@/types/api';
import { currentDeviceIdentity } from '@/lib/platform/runtime';

export async function registerUser(payload: { username: string; password: string }): Promise<{ user_id: number; username: string }> {
  return apiRequest('/api/v1/auth/register', {
    method: 'POST',
    json: payload,
  });
}

export async function loginUser(payload: { username: string; password: string }): Promise<TokenResponse> {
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

import { beforeEach, describe, expect, it } from 'vitest';

import { cachedResponse, clearOfflineCache, isCacheablePath, rememberResponse } from '@/lib/offline-cache';

function token(sub: string): string {
  const b64 = (v: object) => btoa(JSON.stringify(v)).replace(/=+$/, '');
  return `${b64({ alg: 'none' })}.${b64({ sub })}.sig`;
}

describe('offline read cache', () => {
  beforeEach(() => window.sessionStorage.clear());

  it('caches only allowlisted read paths', () => {
    expect(isCacheablePath('/api/v1/conversations?limit=20')).toBe(true);
    expect(isCacheablePath('/api/v1/conversations/7/messages?after_id=0&limit=50')).toBe(true);
    expect(isCacheablePath('/api/v1/auth/me')).toBe(false);
    expect(isCacheablePath('/api/v1/billing/subscription')).toBe(false);
  });

  it('serves the same user and never another user', () => {
    rememberResponse(token('1'), '/api/v1/conversations', [{ id: 3 }]);
    expect(cachedResponse(token('1'), '/api/v1/conversations')).toEqual([{ id: 3 }]);
    expect(cachedResponse(token('2'), '/api/v1/conversations')).toBeUndefined();
    // A different user's first write wipes the previous user's entries.
    rememberResponse(token('2'), '/api/v1/conversations/9/messages', []);
    expect(cachedResponse(token('1'), '/api/v1/conversations')).toBeUndefined();
  });

  it('is cleared on sign-out and bounded in size', () => {
    for (let i = 0; i < 40; i += 1) rememberResponse(token('1'), `/api/v1/conversations/${i}/messages`, [i]);
    expect(cachedResponse(token('1'), '/api/v1/conversations/0/messages')).toBeUndefined();
    expect(cachedResponse(token('1'), '/api/v1/conversations/39/messages')).toEqual([39]);
    clearOfflineCache();
    expect(cachedResponse(token('1'), '/api/v1/conversations/39/messages')).toBeUndefined();
  });
});

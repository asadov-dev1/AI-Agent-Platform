import { describe, expect, it } from 'vitest';

import * as api from '@/lib/api/marketplace';
import type { AuthenticatedRequest } from '@/lib/api/client';

function recorder() {
  const calls: Array<{ path: string; init?: RequestInit & { json?: unknown } }> = [];
  const request = (async (path: string, init?: RequestInit & { json?: unknown }) => {
    calls.push({ path, init });
    return undefined;
  }) as unknown as AuthenticatedRequest;
  return { request, calls };
}

describe('marketplace API client', () => {
  it('builds discovery queries and encodes the search term', async () => {
    const { request, calls } = recorder();
    await api.searchListings(request, { q: 'a&b', kind: 'agent', verified_only: true, sort: 'rating' });
    const url = new URL(calls[0].path, 'http://x');
    expect(url.pathname).toBe('/api/v1/marketplace/listings');
    expect(url.searchParams.get('q')).toBe('a&b');
    expect(url.searchParams.get('kind')).toBe('agent');
    expect(url.searchParams.get('verified_only')).toBe('true');
    expect(url.searchParams.get('sort')).toBe('rating');
  });

  it('sends the accepted capabilities on install and update', async () => {
    const { request, calls } = recorder();
    await api.installListing(request, 3, ['tool:calculator']);
    await api.updateInstall(request, 9, ['tool:calculator', 'tool:http_fetch']);
    expect(calls[0].path).toBe('/api/v1/marketplace/listings/3/install');
    expect(calls[0].init?.json).toEqual({ accept_capabilities: ['tool:calculator'], config: {} });
    expect(calls[1].path).toBe('/api/v1/marketplace/installs/9/update');
    expect(calls[1].init?.json).toEqual({ accept_capabilities: ['tool:calculator', 'tool:http_fetch'] });
  });

  it('uses publisher and admin endpoints for release control and moderation', async () => {
    const { request, calls } = recorder();
    await api.rollbackListing(request, 2, 5);
    await api.reviewVersion(request, 7, false, 'unsafe prompt');
    expect(calls[0].path).toBe('/api/v1/publisher/listings/2/rollback');
    expect(calls[0].init?.json).toEqual({ version_id: 5 });
    expect(calls[1].path).toBe('/api/v1/admin/marketplace/versions/7/review');
    expect(calls[1].init?.json).toEqual({ approve: false, note: 'unsafe prompt' });
  });
});

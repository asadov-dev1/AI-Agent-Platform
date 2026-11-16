import { describe, expect, it, vi } from 'vitest';

import * as api from '@/lib/api/platform';

function recorder() {
  const calls: Array<{ path: string; init?: RequestInit & { json?: unknown } }> = [];
  const request = (async (path: string, init?: RequestInit & { json?: unknown }) => {
    calls.push({ path, init });
    return undefined;
  }) as unknown as api.AuthenticatedRequest;
  return { request, calls };
}

describe('platform API client', () => {
  it('uploads files as multipart without a JSON content type', async () => {
    const { request, calls } = recorder();
    const file = new File(['hello'], 'a.txt', { type: 'text/plain' });
    await api.uploadFile(request, 7, file);
    expect(calls[0].path).toBe('/api/v1/projects/7/files');
    expect(calls[0].init?.method).toBe('POST');
    expect(calls[0].init?.body).toBeInstanceOf(FormData);
    expect(calls[0].init?.json).toBeUndefined();
    expect((calls[0].init?.body as FormData).get('file')).toBeInstanceOf(File);
  });

  it('reuses one idempotency key across every retry of the same upload, new key per upload', async () => {
    vi.useFakeTimers();
    const keys: string[] = [];
    let attempts = 0;
    const request = (async (_p: string, init?: RequestInit) => {
      keys.push((init?.headers as Record<string, string>)['Idempotency-Key']);
      attempts += 1;
      if (attempts < 3) throw Object.assign(new Error('boom'), { status: 503 });
      return { id: 1 };
    }) as unknown as api.AuthenticatedRequest;
    const done = api.uploadFile(request, 7, new File(['x'], 'a.txt'));
    await vi.runAllTimersAsync();
    await done;
    expect(keys).toHaveLength(3);
    expect(new Set(keys).size).toBe(1);
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{16,64}$/);
    await api.uploadFile(request, 7, new File(['x'], 'a.txt'));
    expect(keys[3]).not.toBe(keys[0]);
    vi.useRealTimers();
  });

  it('does not retry validation errors', async () => {
    let attempts = 0;
    const request = (async () => { attempts += 1; throw Object.assign(new Error('bad'), { status: 422 }); }) as unknown as api.AuthenticatedRequest;
    await expect(api.uploadFile(request, 7, new File(['x'], 'a.txt'))).rejects.toThrow('bad');
    expect(attempts).toBe(1);
  });

  it('encodes user-supplied search text', async () => {
    const { request, calls } = recorder();
    await api.listMarketplace(request, 'a&b=c d');
    await api.listAdminUsers(request, 'x&role=admin');
    expect(calls[0].path).toBe('/api/v1/marketplace/agents?search=a%26b%3Dc%20d');
    expect(calls[1].path).toContain('search=x%26role%3Dadmin');
  });

  it('decides approvals and cancels executions on the documented routes', async () => {
    const { request, calls } = recorder();
    await api.decideApproval(request, 5, 'approve', 'ok');
    await api.decideApproval(request, 6, 'reject');
    await api.cancelExecution(request, 9);
    expect(calls.map((c) => c.path)).toEqual([
      '/api/v1/approvals/5/approve', '/api/v1/approvals/6/reject', '/api/v1/executions/9/cancel',
    ]);
    expect(calls[0].init?.json).toEqual({ reason: 'ok' });
    expect(calls[1].init?.json).toEqual({});
  });

  it('only filters the audit log by non-empty fields', async () => {
    const { request, calls } = recorder();
    await api.listAuditLogs(request, { action: '', outcome: 'denied' });
    expect(calls[0].path).toBe('/api/v1/admin/audit-logs?limit=100&outcome=denied');
  });

  it('sends quota overrides as given (null inherits, 0 is unlimited)', async () => {
    const { request, calls } = recorder();
    await api.setUserQuota(request, 3, { monthly_token_limit: null, monthly_cost_limit_usd: '1.5', daily_message_limit: 0 });
    expect(calls[0].init?.method).toBe('PUT');
    expect(calls[0].init?.json).toEqual({ monthly_token_limit: null, monthly_cost_limit_usd: '1.5', daily_message_limit: 0 });
  });

  it('attaches file ids to messages', async () => {
    const { sendMessage } = await import('@/lib/api/messages');
    const { request, calls } = recorder();
    await sendMessage(request, { conversationId: 1, content: 'hi', fileIds: [4, 5] });
    expect((calls[0].init?.json as { file_ids: number[] }).file_ids).toEqual([4, 5]);
    await sendMessage(request, { conversationId: 1, content: 'hi' });
    expect((calls[1].init?.json as { file_ids: number[] }).file_ids).toEqual([]);
    vi.restoreAllMocks();
  });
});

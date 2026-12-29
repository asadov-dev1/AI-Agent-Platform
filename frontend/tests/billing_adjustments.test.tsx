import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const calls: Array<{ path: string; method: string; json?: unknown; headers?: Record<string, string> }> = [];
let rows: Array<Record<string, unknown>> = [];
let failNextPost = false;

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    requestAuthenticated: async (path: string, init?: RequestInit & { json?: unknown }) => {
      const method = init?.method ?? 'GET';
      calls.push({ path, method, json: init?.json, headers: init?.headers as Record<string, string> | undefined });
      if (path === '/api/v1/admin/billing/accounts/7/adjustments' && method === 'GET') return rows;
      if (path === '/api/v1/admin/billing/accounts/7/adjustments' && method === 'POST') {
        if (failNextPost) {
          failNextPost = false;
          throw new Error('Network unavailable');
        }
        const body = init?.json as { kind: string; amount_cents: number; reason: string };
        const created = {
          id: 22, payment_id: null, kind: body.kind, amount_cents: body.amount_cents, currency: 'USD',
          reason: body.reason, status: 'completed', actor_user_id: 1, created_at: '2026-12-02T00:00:00Z',
        };
        rows = [created, ...rows];
        return created;
      }
      return [];
    },
  }),
}));

import { AccountAdjustments } from '@/components/platform/billing-admin';

beforeEach(() => {
  calls.length = 0;
  failNextPost = false;
  rows = [{
    id: 11, payment_id: 5, kind: 'refund', amount_cents: 500, currency: 'USD', reason: 'old refund',
    status: 'completed', actor_user_id: 1, created_at: '2026-12-01T00:00:00Z',
  }];
});

afterEach(() => { cleanup(); });

describe('AccountAdjustments', () => {
  it('validates and posts a manual credit with an idempotency key, then reloads the ledger', async () => {
    render(<AccountAdjustments accountId={7} canWrite />);
    expect(await screen.findByText(/old refund/)).toBeTruthy();
    const amount = screen.getByLabelText('Summa (sent)');
    const reason = screen.getByLabelText('Sabab');
    const submit = screen.getByRole('button', { name: "Qo'shish" });

    fireEvent.change(amount, { target: { value: '0' } });
    fireEvent.change(reason, { target: { value: 'bad' } });
    fireEvent.click(submit);
    expect(await screen.findByText(/Summa 1 dan 1 000 000 000 000 sentgacha/)).toBeTruthy();
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(0);

    fireEvent.change(amount, { target: { value: '1250' } });
    fireEvent.change(reason, { target: { value: '  service credit  ' } });
    fireEvent.click(submit);
    await waitFor(() => expect(calls.filter((c) => c.method === 'POST')).toHaveLength(1));
    const post = calls.find((c) => c.method === 'POST')!;
    expect(post.json).toEqual({ kind: 'credit', amount_cents: 1250, reason: 'service credit' });
    expect(typeof post.headers?.['Idempotency-Key']).toBe('string');
    expect(post.headers!['Idempotency-Key'].length).toBeGreaterThanOrEqual(8);
    expect(await screen.findByText(/service credit/)).toBeTruthy();
    expect(screen.getByText('$12.50')).toBeTruthy();
    expect(screen.getByRole('status').textContent).toBe('Tuzatish yozildi.');
  });

  it('reuses the same idempotency key when retrying an unresolved submission', async () => {
    failNextPost = true;
    render(<AccountAdjustments accountId={7} canWrite />);
    await screen.findByText(/old refund/);
    fireEvent.change(screen.getByLabelText('Turi'), { target: { value: 'adjustment' } });
    fireEvent.change(screen.getByLabelText('Summa (sent)'), { target: { value: '99' } });
    fireEvent.change(screen.getByLabelText('Sabab'), { target: { value: 'rounding' } });
    fireEvent.click(screen.getByRole('button', { name: "Qo'shish" }));
    expect(await screen.findByText('Network unavailable')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: "Qo'shish" }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'POST')).toHaveLength(2));
    const posts = calls.filter((c) => c.method === 'POST');
    expect(posts[0].json).toEqual({ kind: 'adjustment', amount_cents: 99, reason: 'rounding' });
    expect(posts[0].headers?.['Idempotency-Key']).toBe(posts[1].headers?.['Idempotency-Key']);
    expect(await screen.findByText(/rounding/)).toBeTruthy();
  });

  it('hides the entry form for read-only administrators', async () => {
    render(<AccountAdjustments accountId={7} canWrite={false} />);
    expect(await screen.findByText(/old refund/)).toBeTruthy();
    expect(screen.queryByLabelText('Summa (sent)')).toBeNull();
    expect(screen.queryByRole('button', { name: "Qo'shish" })).toBeNull();
  });
});

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

const calls: Array<{ path: string; method: string; json?: unknown }> = [];
let overview: Record<string, unknown>;

const PRO = { id: 2, key: 'pro', name: 'Pro', description: 'Power users', scope: 'individual', price_cents_month: 2000, price_cents_year: 20000,
  currency: 'USD', min_seats: 1, max_seats: 1, trial_days: 0, self_serve: true, limits: { monthly_tokens: 5000000 }, features: { priority_support: true }, purchasable: true };
const FREE = { ...PRO, id: 1, key: 'free', name: 'Free', price_cents_month: 0, price_cents_year: 0, self_serve: false, limits: {}, features: {}, purchasable: false };

vi.mock('@/components/providers/auth-provider', () => ({
  useAuth: () => ({
    isAuthenticated: true,
    getAccessToken: () => 'tok',
    requestAuthenticated: async (path: string, init?: RequestInit & { json?: unknown }) => {
      const method = init?.method ?? 'GET';
      calls.push({ path, method, json: init?.json });
      if (path === '/api/v1/billing/overview') return overview;
      if (path === '/api/v1/billing/plans') return [FREE, PRO];
      if (path.startsWith('/api/v1/billing/invoices')) return [{ id: 5, number: 'INV-5', status: 'paid', currency: 'USD', subtotal_cents: 2000, tax_cents: 0, total_cents: 2000, amount_paid_cents: 2000, amount_refunded_cents: 0, period_start: null, period_end: null, hosted_invoice_url: null, issued_at: '2026-11-16T00:00:00Z', paid_at: null, created_at: '2026-11-16T00:00:00Z' }];
      if (path.startsWith('/api/v1/billing/payments')) return [];
      if (path === '/api/v1/billing/checkout') return { checkout_id: 1, url: 'http://pay.example/checkout', provider: 'test' };
      if (path === '/api/v1/billing/subscription/cancel') return overview;
      return [];
    },
  }),
}));

import { BillingPanel } from '@/components/platform/billing-panel';

const base = { plan: FREE, source: 'free', subscription: null, seats_in_use: null, billing_owner_user_id: null, billing_email: null, provider: 'test',
  usage: [
    { meter: 'llm_tokens', label: 'Model tokens', used: '1200', limit: '5000', unit: 'tokens', window: 'month', exceeded: false },
    { meter: 'api_requests', label: 'API requests', used: '3', limit: null, unit: 'requests', window: 'month', exceeded: false },
  ] };

afterEach(() => { cleanup(); calls.length = 0; });

describe('BillingPanel', () => {
  it('shows the Free plan, usage with caps, plans and invoices', async () => {
    overview = base;
    render(<BillingPanel />);
    await waitFor(() => expect(screen.getByText('Current plan')).toBeTruthy());
    expect(screen.getByText(/the default plan/)).toBeTruthy();
    expect(screen.getByLabelText('Model tokens used')).toBeTruthy();   // capped meter has a progress bar
    expect(screen.queryByLabelText('API requests used')).toBeNull();   // uncapped: no fake bar
    expect(screen.getByText(/no cap/)).toBeTruthy();
    await waitFor(() => expect(screen.getByText('INV-5')).toBeTruthy());
    expect(screen.getByText(/Included for everyone/)).toBeTruthy();
    expect(screen.getByText(/Test mode/)).toBeTruthy();
  });

  it('starts a checkout through the API (never marks anything paid client-side)', async () => {
    overview = base;
    const assign = vi.fn();
    Object.defineProperty(window, 'location', { value: { ...window.location, assign }, writable: true });
    render(<BillingPanel />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Subscribe' })).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: 'Subscribe' }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith('http://pay.example/checkout'));
    expect(calls.find((c) => c.path === '/api/v1/billing/checkout')?.json).toEqual({ plan_key: 'pro', interval: 'month' });
  });

  it('shows cancellation and scheduled-change state for a subscriber', async () => {
    overview = { ...base, plan: PRO, source: 'subscription', subscription: { id: 1, plan_key: 'pro', status: 'active', interval: 'month', seats: 1, provider: 'test',
      current_period_start: null, current_period_end: '2026-12-16T00:00:00Z', trial_end: null, cancel_at_period_end: true, canceled_at: null,
      pending_plan_key: null, pending_interval: null, pending_seats: null } };
    render(<BillingPanel />);
    await waitFor(() => expect(screen.getByText(/Scheduled to cancel/)).toBeTruthy());
    expect(screen.getByRole('button', { name: 'Resume subscription' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Update subscription' })).toBeTruthy();
  });
});

import { describe, expect, it } from 'vitest';

import * as api from '@/lib/api/proactive';
import type { AuthenticatedRequest } from '@/lib/api/client';

function recorder() {
  const calls: Array<{ path: string; init?: RequestInit & { json?: unknown } }> = [];
  const request = (async (path: string, init?: RequestInit & { json?: unknown }) => {
    calls.push({ path, init });
    return undefined;
  }) as unknown as AuthenticatedRequest;
  return { request, calls };
}

const prefs: api.NotificationPreferences = {
  in_app_enabled: true, min_severity: 'info', muted_kinds: [], timezone: 'UTC', quiet_enabled: false,
  quiet_start_minute: 1320, quiet_end_minute: 420, critical_bypass_quiet: true, max_per_hour: 20,
  email_enabled: true, email_min_severity: 'warning',
  email_address: 'a@example.com', email_verified: true, email_available: true,
};

describe('proactive API client', () => {
  it('never sends read-only email fields with preferences', async () => {
    const { request, calls } = recorder();
    await api.putPreferences(request, prefs);
    expect(calls[0].init?.method).toBe('PUT');
    const body = calls[0].init?.json as Record<string, unknown>;
    expect(body).not.toHaveProperty('email_address');
    expect(body).not.toHaveProperty('email_verified');
    expect(body).not.toHaveProperty('email_available');
    expect(body.email_enabled).toBe(true);
    expect(prefs.email_address).toBe('a@example.com'); // caller's object untouched
  });

  it('uses the email verification endpoints', async () => {
    const { request, calls } = recorder();
    await api.startEmailVerification(request, 'a@example.com');
    await api.verifyEmail(request, '123456');
    await api.removeEmail(request);
    expect(calls.map((c) => [c.init?.method, c.path])).toEqual([
      ['POST', '/api/v1/proactive/notification-preferences/email'],
      ['POST', '/api/v1/proactive/notification-preferences/email/verify'],
      ['DELETE', '/api/v1/proactive/notification-preferences/email'],
    ]);
    expect(calls[1].init?.json).toEqual({ code: '123456' });
  });

  it('routes monitor and goal lifecycle actions', async () => {
    const { request, calls } = recorder();
    await api.monitorAction(request, 4, 'check');
    await api.goalAction(request, 9, 'pause');
    expect(calls[0].path).toBe('/api/v1/proactive/monitors/4/check');
    expect(calls[1].path).toBe('/api/v1/proactive/goals/9/pause');
  });
});

import { expect, type Page } from '@playwright/test';

import { resolveE2eApiUrl } from './e2e-target';

export const E2E_API_URL = resolveE2eApiUrl(process.env);

/**
 * Records browser console errors, uncaught page errors, failed requests and
 * API responses >= 500 for one page, plus any request that leaves the
 * isolated stack for another API (a live-endpoint leak).
 *
 * `allow` filters out expected noise by regex (match on the message/URL).
 */
export function watchPage(page: Page, allow: RegExp[] = []) {
  const consoleErrors: string[] = [];
  const failedRequests: string[] = [];
  const serverErrors: string[] = [];
  const foreignApiCalls: string[] = [];
  const allowed = (s: string) => allow.some((r) => r.test(s));
  const apiOrigin = new URL(E2E_API_URL);

  page.on('console', (m) => {
    if (m.type() === 'error' && !allowed(m.text())) consoleErrors.push(m.text());
  });
  page.on('pageerror', (e) => { if (!allowed(e.message)) consoleErrors.push(`pageerror: ${e.message}`); });
  page.on('requestfailed', (r) => {
    const line = `${r.method()} ${r.url()} -> ${r.failure()?.errorText ?? 'failed'}`;
    // Navigations away abort in-flight fetches/SSE; those are not defects.
    if (r.failure()?.errorText === 'net::ERR_ABORTED') return;
    if (!allowed(line)) failedRequests.push(line);
  });
  page.on('response', (r) => {
    if (r.status() >= 500 && !allowed(r.url())) serverErrors.push(`${r.status()} ${r.request().method()} ${r.url()}`);
  });
  page.on('request', (r) => {
    const u = new URL(r.url());
    if (u.pathname.startsWith('/api/') && u.origin !== apiOrigin.origin) {
      foreignApiCalls.push(r.url());
    }
  });

  return {
    consoleErrors, failedRequests, serverErrors, foreignApiCalls,
    assertClean() {
      expect.soft(foreignApiCalls, 'requests to an API other than E2E_API_URL').toEqual([]);
      expect.soft(serverErrors, 'API responses >= 500').toEqual([]);
      expect.soft(failedRequests, 'failed network requests').toEqual([]);
      expect(consoleErrors, 'browser console errors').toEqual([]);
    },
  };
}

export async function registerViaUi(page: Page, prefix: string): Promise<string> {
  const username = `${prefix}_${Date.now()}_${Math.floor(Math.random() * 1e4)}`;
  await page.goto('/register');
  await page.fill('#username', username);
  await page.fill('#password', 'testpass123');
  await page.click('button[type="submit"]');
  await page.waitForURL('**/chat**', { timeout: 30_000 });
  return username;
}

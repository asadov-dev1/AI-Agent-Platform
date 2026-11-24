import { test, expect } from '@playwright/test';

import { watchPage } from './e2e-diagnostics';

// Full browser auth lifecycle: register, catalog loads, authenticated
// reload keeps the session, sign out, protected route bounces to /login,
// sign back in. Console errors, failed requests, 5xx responses and calls to
// any API other than E2E_API_URL fail the test.
test('Register, authenticated reload, sign out and login flow', async ({ page }) => {
  const watch = watchPage(page);
  const username = `playwright_test_user_${Date.now()}`;
  const password = 'testpass123';

  await page.goto('/register');
  await page.fill('#username', username);
  await page.fill('#password', password);
  await page.click('button[type="submit"]');
  await page.waitForURL('**/chat**', { timeout: 30000 });

  const model = page.locator('select[aria-label="Preferred model"]');
  await expect(model).toBeVisible({ timeout: 10000 });
  // The catalog is fetched after mount and the select is briefly enabled
  // with only "Auto model" before loading starts: wait for real options.
  await expect.poll(() => page.locator('select[aria-label="Preferred model"]:enabled option').count(), { timeout: 15000 })
    .toBeGreaterThan(1);
  expect(await model.locator('option').allTextContents()).not.toContain('Loading models…');

  // Authenticated reload: the session is restored, not sent back to /login.
  await page.reload();
  await expect(model).toBeVisible({ timeout: 15000 });
  expect(new URL(page.url()).pathname).toMatch(/^\/chat/);

  // Sign out: the refresh session is gone, so a protected route redirects.
  await page.getByRole('button', { name: 'Sign out', exact: true }).first().click();
  await page.waitForURL('**/login**', { timeout: 15000 });
  await page.goto('/chat');
  await page.waitForURL('**/login**', { timeout: 15000 });

  // Sign back in with the same credentials.
  await page.fill('#username', username);
  await page.fill('#password', password);
  await page.click('button[type="submit"]');
  await page.waitForURL('**/chat**', { timeout: 30000 });
  await expect(model).toBeVisible({ timeout: 10000 });

  watch.assertClean();
});

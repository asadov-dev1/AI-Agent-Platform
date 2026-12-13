import { expect, test } from '@playwright/test';

// Real screenshots for the public homepage. Each shot is the actual page of a
// freshly registered user on the isolated stack; nothing is drawn or mocked.
const OUT = 'public/screenshots';

test('capture application screenshots', async ({ page }) => {
  test.setTimeout(240000);
  await page.goto('/register');
  await page.fill('#username', `demo_${Date.now()}`);
  await page.fill('#password', 'screenshot-pass-123');
  await page.click('button[type="submit"]');
  await page.waitForURL('**/chat**', { timeout: 30000 });

  // Chat and Marketplace are not captured here: on the isolated stack the
  // model is a test stub and the marketplace holds a test fixture, neither of
  // which may be presented as real product output. Capture those against a
  // deployment with a real provider and real listings.

  for (const [path, heading] of [
    ['/agents', 'Agents'], ['/goals', 'Goals'], ['/workflows', 'Workflows'], ['/settings', 'Settings'],
  ] as const) {
    await page.goto(path);
    await expect(page.getByRole('heading', { level: 1, name: heading })).toBeVisible({ timeout: 20000 });
    await page.waitForTimeout(1500);
    await page.screenshot({ path: `${OUT}${path}.png` });
  }
});

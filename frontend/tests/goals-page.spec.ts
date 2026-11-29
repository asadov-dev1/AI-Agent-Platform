import { test, expect } from '@playwright/test';

// Real-browser check of the pages that show goal / workflow runs (the
// goal-run view renders approval checkpoints, recovery and partial results):
// a signed-in user can open them, and they hydrate without console errors.
test('goals and workflows pages render for a signed-in user without hydration errors', async ({ page }) => {
  const problems: string[] = [];
  page.on('console', (m) => { if (m.type() === 'error') problems.push(m.text()); });
  page.on('pageerror', (e) => problems.push(e.message));

  await page.goto('/register');
  await page.fill('#username', `goals_${Date.now()}`);
  await page.fill('#password', 'testpass123');
  await page.click('button[type="submit"]');
  await page.waitForURL('**/chat**', { timeout: 20000 });

  await page.goto('/goals');
  await expect(page.getByRole('heading', { level: 1, name: 'Goals' })).toBeVisible({ timeout: 15000 });
  await expect(page.getByText('Goal runs')).toBeVisible();
  await page.reload();
  await expect(page.getByRole('heading', { level: 1, name: 'Goals' })).toBeVisible({ timeout: 15000 });

  await page.goto('/workflows');
  await expect(page.getByRole('heading', { level: 1, name: 'Workflows' })).toBeVisible({ timeout: 15000 });

  expect(problems.filter((p) => /hydrat/i.test(p))).toEqual([]);
  expect(problems).toEqual([]);
});

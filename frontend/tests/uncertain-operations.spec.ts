import { test, expect } from '@playwright/test';

// Real-browser check of the Uncertain actions view against the isolated E2E
// API: reachable from the primary navigation, hydrates cleanly, shows its
// empty state, and a deep link to an operation the user does not own shows
// the API's refusal instead of data.
test('uncertain actions view renders, hydrates cleanly and refuses unknown operations', async ({ page }) => {
  const problems: string[] = [];
  page.on('console', (m) => { if (m.type() === 'error' && !/404|Not Found/i.test(m.text())) problems.push(m.text()); });
  page.on('pageerror', (e) => problems.push(e.message));

  await page.goto('/register');
  await page.fill('#username', `pw_unc_${Date.now()}`);
  await page.fill('#password', 'testpass123');
  await page.click('button[type="submit"]');
  await page.waitForURL('**/chat**', { timeout: 20000 });

  const nav = page.getByRole('complementary', { name: 'Primary' });
  await nav.getByRole('link', { name: 'Uncertain actions' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Uncertain actions' })).toBeVisible({ timeout: 15000 });
  await expect(page.getByText('No actions with an uncertain outcome.')).toBeVisible({ timeout: 15000 });
  await expect(page.getByText('Nothing settled yet.')).toBeVisible();

  await page.goto('/operations#op-999999');
  await expect(page.getByText('Operation not found')).toBeVisible({ timeout: 15000 });
  await expect(page.getByRole('button', { name: 'It took effect' })).toHaveCount(0);

  expect(problems.filter((p) => /hydrat|did not match/i.test(p))).toEqual([]);
  expect(problems).toEqual([]);
});

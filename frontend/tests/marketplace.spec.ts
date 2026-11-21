import { test, expect } from '@playwright/test';

import { registerViaUi, watchPage } from './e2e-diagnostics';

// Needs the listing published by `scripts/e2e_stack.sh seed`.
const LISTING = 'E2E Calc Helper';

test('marketplace: browse, filter, consent-gated install, disable and uninstall', async ({ page }) => {
  const watch = watchPage(page);
  await registerViaUi(page, 'pw_market');

  await page.goto('/marketplace');
  await expect(page.getByRole('heading', { level: 1, name: 'Marketplace' })).toBeVisible({ timeout: 15_000 });
  // Listing cards sit inside the "Browse" Card (also .panel-card): match the innermost.
  const leaf = '.panel-card:not(:has(.panel-card))';
  const card = page.locator(leaf, { hasText: LISTING }).filter({ hasNot: page.getByRole('button', { name: 'Uninstall' }) });
  await expect(card).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText('You have not installed anything yet.')).toBeVisible();

  // Search narrows the list; a non-matching query shows the empty state.
  await page.getByLabel('Search').fill('no-such-listing-zzz');
  await expect(page.getByText('Nothing matches.', { exact: false })).toBeVisible({ timeout: 15_000 });
  await page.getByLabel('Search').fill('Calc');
  await expect(card).toBeVisible({ timeout: 15_000 });

  // Install requires explicit consent to the declared capabilities.
  await card.getByRole('button', { name: 'Review & install' }).click();
  await expect(page.getByText('tool:calculator').first()).toBeVisible({ timeout: 15_000 });
  const install = page.getByRole('button', { name: /^Install/ });
  await expect(install).toBeDisabled();
  await page.getByRole('checkbox', { name: /grant|capabilit|accept/i }).check();
  await expect(install).toBeEnabled();
  await install.click();

  const mine = page.locator(leaf, { hasText: LISTING }).filter({ has: page.getByRole('button', { name: 'Uninstall' }) });
  await expect(mine).toBeVisible({ timeout: 15_000 });
  await expect(card.getByText('installed')).toBeVisible();

  await mine.getByRole('button', { name: 'Disable' }).click();
  await expect(mine.getByRole('button', { name: 'Enable' })).toBeVisible({ timeout: 15_000 });

  page.once('dialog', (d) => { void d.accept(); });
  await mine.getByRole('button', { name: 'Uninstall' }).click();
  await expect(page.getByText('You have not installed anything yet.')).toBeVisible({ timeout: 15_000 });

  watch.assertClean();
});

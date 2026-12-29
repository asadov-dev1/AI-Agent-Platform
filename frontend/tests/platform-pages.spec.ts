import { test, expect } from '@playwright/test';
import { watchPage } from './e2e-diagnostics';

// Real-browser verification of the platform pages against the running API
// (NEXT_PUBLIC_API_URL): hydration is clean, every page renders for a
// signed-in user, the admin page is withheld from non-admins, and a file
// can be uploaded and its extracted text read back.
test('platform pages render without hydration errors; upload round-trip works', async ({ page }) => {
  const watch = watchPage(page);
  const problems: string[] = [];
  page.on('console', (m) => { if (m.type() === 'error') problems.push(m.text()); });
  page.on('pageerror', (e) => problems.push(e.message));

  await page.goto('/register');
  await page.fill('#username', `pw_${Date.now()}`);
  await page.fill('#password', 'testpass123');
  await page.click('button[type="submit"]');
  await page.waitForURL('**/chat**', { timeout: 20000 });

  // Primary navigation lives in the sidebar since the grouped-nav layout.
  const nav = page.getByRole('complementary', { name: 'Primary' });
  for (const [label, heading] of [
    ['Notifications', 'Notifications'], ['Memory', 'Memory'], ['Agents', 'Agents'],
    ['Workflows', 'Workflows'], ['Approvals', 'Ruxsatlar'], ['Integrations', 'Integratsiyalar'],
    ['Evaluations', 'Evaluations'],
  ] as const) {
    await nav.getByRole('link', { name: label }).click();
    await expect(page.getByRole('heading', { level: 1, name: heading })).toBeVisible({ timeout: 15000 });
  }
  // Non-admins are not offered the Admin page, and cannot use it by URL.
  await expect(nav.getByRole('link', { name: 'Admin' })).toHaveCount(0);
  await page.goto('/admin');
  await expect(page.getByText('You do not have access to this page.')).toBeVisible({ timeout: 15000 });

  // Memory: save and see it listed.
  await page.goto('/memory');
  await page.fill('#memory-content', 'Browser test prefers green tea');
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page.getByText('Browser test prefers green tea').first()).toBeVisible({ timeout: 15000 });

  // Files: needs a project. Workspaces and projects are created on
  // /workspaces (Checkpoint 1); creating them makes them the active
  // app-wide selection that /files uses.
  await page.goto('/workspaces');
  await page.getByLabel('New workspace name').fill('PW workspace');
  await page.getByRole('button', { name: 'Create', exact: true }).click();
  await page.getByLabel('New project name').fill('PW project');
  await page.getByRole('button', { name: 'Create project', exact: true }).click();
  // Scope to the page region: the header workspace switcher also lists the
  // project as a (hidden) <option>, which precedes it in DOM order.
  await expect(
    page.getByRole('region', { name: 'Workspaces & projects' }).getByText('PW project').first(),
  ).toBeVisible({ timeout: 15000 });
  await page.goto('/files');
  // Wait until the project's file list has loaded (input enabled, panel settled).
  await expect(page.getByText('No files in this project yet.')).toBeVisible({ timeout: 15000 });
  await page.setInputFiles('#file-input', { name: 'note.txt', mimeType: 'text/plain', buffer: Buffer.from('browser upload kestrel') });
  await expect(page.getByRole('cell', { name: 'note.txt' })).toBeVisible({ timeout: 15000 });
  await expect(page.getByText('ready')).toBeVisible({ timeout: 20000 });
  await page.getByRole('button', { name: 'Text' }).click();
  await expect(page.locator('pre')).toContainText('browser upload kestrel');

  const hydration = problems.filter((p) => /hydrat/i.test(p));
  expect(hydration).toEqual([]);
  watch.assertClean();
});

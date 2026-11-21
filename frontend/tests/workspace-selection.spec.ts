import { test, expect, type Page } from '@playwright/test';

import { registerViaUi, watchPage } from './e2e-diagnostics';

async function createWorkspaceWithProject(page: Page, ws: string, project: string) {
  await page.goto('/workspaces');
  await page.getByLabel('New workspace name').fill(ws);
  await page.getByRole('button', { name: 'Create', exact: true }).click();
  // Wait for the detail panel to switch to the new workspace; it re-mounts
  // and would clear a project name typed before the switch.
  const region = page.getByRole('region', { name: 'Workspaces & projects' });
  await expect(region.getByRole('heading', { level: 2, name: ws })).toBeVisible({ timeout: 15_000 });
  await page.getByLabel('New project name').fill(project);
  await page.getByRole('button', { name: 'Create project', exact: true }).click();
  await expect(
    page.getByRole('region', { name: 'Workspaces & projects' }).getByText(project).first(),
  ).toBeVisible({ timeout: 15_000 });
}

test('workspace/project selection is app-wide, survives reload and scopes /files', async ({ page }) => {
  test.setTimeout(120_000);
  const watch = watchPage(page);
  await registerViaUi(page, 'pw_ws');

  await createWorkspaceWithProject(page, 'Alpha WS', 'Alpha project');
  await createWorkspaceWithProject(page, 'Beta WS', 'Beta project');

  const sidebar = page.getByRole('complementary', { name: 'Primary' });
  const wsSelect = sidebar.getByRole('combobox', { name: 'Workspace', exact: true });
  const projectSelect = sidebar.getByRole('combobox', { name: 'Project', exact: true });
  // The most recently created workspace/project is the active selection.
  await expect(wsSelect.locator('option:checked')).toHaveText('Beta WS');
  await expect(projectSelect.locator('option:checked')).toHaveText('Beta project');

  // Upload a file into Beta so the two projects are distinguishable.
  await page.goto('/files');
  await expect(page.getByText('No files in this project yet.')).toBeVisible({ timeout: 15_000 });
  await page.setInputFiles('#file-input', { name: 'beta.txt', mimeType: 'text/plain', buffer: Buffer.from('beta only') });
  await expect(page.getByRole('cell', { name: 'beta.txt' })).toBeVisible({ timeout: 15_000 });

  // Switch to Alpha from the sidebar: project resets, then pick Alpha's.
  await wsSelect.selectOption({ label: 'Alpha WS' });
  await expect(projectSelect).toBeEnabled({ timeout: 15_000 });
  await projectSelect.selectOption({ label: 'Alpha project' });
  await expect(page.getByText('No files in this project yet.')).toBeVisible({ timeout: 15_000 });
  await expect(page.getByRole('cell', { name: 'beta.txt' })).toHaveCount(0);

  // Selection persists across a full reload.
  await page.reload();
  await expect(wsSelect.locator('option:checked')).toHaveText('Alpha WS', { timeout: 15_000 });
  await expect(projectSelect.locator('option:checked')).toHaveText('Alpha project', { timeout: 15_000 });
  await expect(page.getByText('No files in this project yet.')).toBeVisible({ timeout: 15_000 });

  // And switching back shows Beta's file again.
  await wsSelect.selectOption({ label: 'Beta WS' });
  await expect(projectSelect).toBeEnabled({ timeout: 15_000 });
  await projectSelect.selectOption({ label: 'Beta project' });
  await expect(page.getByRole('cell', { name: 'beta.txt' })).toBeVisible({ timeout: 15_000 });

  watch.assertClean();
});

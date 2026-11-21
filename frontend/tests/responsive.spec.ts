import { test, expect, type Page } from '@playwright/test';

import { registerViaUi, watchPage } from './e2e-diagnostics';

const VIEWPORTS = [
  { name: 'mobile', width: 390, height: 844, drawer: true },
  { name: 'tablet', width: 820, height: 1180, drawer: true },
  { name: 'desktop', width: 1440, height: 900, drawer: false },
] as const;

const PAGES = ['/chat', '/workspaces', '/files', '/marketplace', '/memory', '/agents', '/settings', '/notifications'];

async function horizontalOverflow(page: Page): Promise<number> {
  return page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
}

test('core pages fit mobile, tablet and desktop viewports; navigation is reachable', async ({ page }) => {
  test.setTimeout(240_000);
  const watch = watchPage(page);
  await registerViaUi(page, 'pw_resp');

  for (const vp of VIEWPORTS) {
    await page.setViewportSize({ width: vp.width, height: vp.height });
    for (const path of PAGES) {
      await page.goto(path);
      await expect(page.locator('main').first()).toBeVisible({ timeout: 15_000 });
      await page.waitForLoadState('networkidle');
      expect(await horizontalOverflow(page), `${vp.name} ${path} horizontal overflow (px)`).toBeLessThanOrEqual(1);
    }

    // Primary navigation: a drawer on narrow screens, the sidebar on desktop.
    await page.goto('/chat');
    const openNav = page.getByRole('button', { name: 'Open navigation' });
    if (vp.drawer) {
      await expect(openNav).toBeVisible();
      await openNav.click();
      const drawer = page.getByRole('dialog', { name: 'Navigation' });
      await expect(drawer).toBeVisible();
      await drawer.getByRole('link', { name: 'Memory' }).click();
      await expect(page.getByRole('heading', { level: 1, name: 'Memory' })).toBeVisible({ timeout: 15_000 });
      await expect(drawer).toBeHidden();
    } else {
      await expect(openNav).toBeHidden();
      await page.getByRole('complementary', { name: 'Primary' }).getByRole('link', { name: 'Memory' }).click();
      await expect(page.getByRole('heading', { level: 1, name: 'Memory' })).toBeVisible({ timeout: 15_000 });
    }
    await page.screenshot({ path: `test-results/responsive-${vp.name}-memory.png`, fullPage: true });
  }

  watch.assertClean();
});

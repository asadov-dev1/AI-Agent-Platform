import { test, expect } from '@playwright/test';

test('Register and login flow', async ({ page }) => {
  page.on('console', msg => {
    if (msg.type() === 'error') {
      console.log('Console error:', msg.text());
    }
  });
  page.on('pageerror', error => {
    console.log('Page error:', error.message);
  });
  
  // Go to register
  await page.goto('/register');
  await page.waitForLoadState('networkidle');
  
  // Fill form
  await page.fill('#username', `playwright_test_user_${Date.now()}`);
  await page.fill('#password', 'testpass123');
  
  // Click submit
  await page.click('button[type="submit"]');
  
  // Wait for navigation to chat
  await page.waitForURL('**/chat**', { timeout: 30000 });
  await page.waitForLoadState('networkidle');
  
  // Check for selectors
  await expect(page.locator('select[aria-label="Preferred model"]')).toBeVisible({ timeout: 10000 });
  // The catalog is fetched after mount and the select is briefly enabled
  // with only "Auto model" before loading starts: wait for real options.
  await expect.poll(() => page.locator('select[aria-label="Preferred model"]:enabled option').count(), { timeout: 15000 })
    .toBeGreaterThan(1);
  
  // Check options
  const modelOptions = await page.locator('select[aria-label="Preferred model"] option').allTextContents();
  console.log('Model options:', modelOptions);
  
  expect(modelOptions.length).toBeGreaterThan(1);
  expect(modelOptions).not.toContain('Loading models…');
});

import { test, expect } from '@playwright/test';

test.describe('C1 Browser Verification Hydration', () => {
  test('1. /chat loads without hydration mismatch (no auth required for hydration check)', async ({ page }) => {
    const errors: string[] = [];
    page.on('console', msg => {
      if (msg.type() === 'error') {
        errors.push(msg.text());
      }
    });
    page.on('pageerror', error => {
      errors.push(error.message);
    });
    
    await page.goto('/chat');
    await page.waitForLoadState('networkidle');
    
    const hydrationErrors = errors.filter((e: string) => 
      e.toLowerCase().includes('hydration') || e.toLowerCase().includes('hydrate')
    );
    expect(hydrationErrors.length).toBe(0);
  });

  test('2. /chat loads without hydration mismatch (persisted session)', async ({ page }) => {
    // Step 1: Register a new user
    await page.goto('/register');
    await page.waitForLoadState('networkidle');
    await page.fill('#username', `hyd_user_${Date.now()}`);
    await page.fill('#password', 'testpass123');
    await page.click('button[type="submit"]');
    await page.waitForURL('**/chat**', { timeout: 15000 });
    await page.waitForLoadState('networkidle');

    // Step 2: Save storageState to persist the authenticated session
    await page.context().storageState({ path: '/tmp/auth.json' });

    // Step 3: Reload the page to test persisted-session hydration
    await page.reload();
    await page.waitForLoadState('networkidle');

    // Step 4: Check for hydration-related console errors
    const hydrationErrors: string[] = [];
    page.on('console', msg => {
      if (msg.type() === 'error') {
        hydrationErrors.push(msg.text());
      }
    });
    page.on('pageerror', (error: Error) => {
      hydrationErrors.push(error.message);
    });

    // Wait a moment for hydration to complete
    await page.waitForTimeout(500);

    const hydrationRelatedErrors = hydrationErrors.filter((e: string) => 
      e.toLowerCase().includes('hydration') || e.toLowerCase().includes('hydrate')
    );

    expect(hydrationRelatedErrors.length).toBe(0);

    const noLoadingShell = await page.locator('.session-loading-shell').count() === 0;
    const hasWorkspace = await page.locator('.workspace-shell').count() > 0;

    expect(noLoadingShell).toBe(true);
    expect(hasWorkspace).toBe(true);

    await expect(page.locator('select[aria-label="Preferred model"]')).toBeVisible({ timeout: 10000 });
  });
});

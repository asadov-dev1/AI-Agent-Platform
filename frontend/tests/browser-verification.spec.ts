import { test, expect } from '@playwright/test';

import { resolveE2eApiUrl } from './e2e-target';

test.describe('C1 Browser Verification', () => {
  // Errors are collected in the browser (init script) so that
  // page.evaluate(() => window._errors) sees console + uncaught errors.
  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => {
      const w = window as unknown as { _errors: string[] };
      w._errors = [];
      const orig = console.error.bind(console);
      console.error = (...args: unknown[]) => { w._errors.push(args.map(String).join(' ')); orig(...args); };
      window.addEventListener('error', (e) => w._errors.push(e.message));
    });
  });

  const TEST_USERNAME = `browser_test_user_${Date.now()}`;
  const TEST_PASS = 'testpass123';

  // Each caller gets its own account (created through the API) and then
  // signs in through the UI. A module-level username is not stable: after
  // a failure Playwright restarts the worker and re-evaluates this file.
  const API_URL = resolveE2eApiUrl(process.env);
  async function login(page: import('@playwright/test').Page) {
    const username = `browser_login_${Date.now()}_${Math.floor(Math.random() * 1e6)}`;
    const res = await page.request.post(`${API_URL}/api/v1/auth/register`, { data: { username, password: TEST_PASS } });
    expect(res.status()).toBe(201);
    await page.goto('/login');
    await page.waitForLoadState('networkidle');

    await page.fill('#username', username);
    await page.fill('#password', TEST_PASS);
    await page.click('button[type="submit"]');
    await page.waitForURL('**/chat**', { timeout: 30000 });
    await page.waitForLoadState('networkidle');
  }

  test('1. /chat loads without hydration mismatch (after register)', async ({ page }) => {
    await page.goto('/register');
    await page.waitForLoadState('networkidle');
    
    await page.fill('#username', TEST_USERNAME);
    await page.fill('#password', 'testpass123');
    await page.click('button[type="submit"]');
    await page.waitForURL('**/chat**', { timeout: 30000 });
    await page.waitForLoadState('networkidle');
    
    // Check for hydration errors in console
    const errors = (await page.evaluate(() => (window as unknown as { _errors: string[] })._errors)) as string[];
    const hydrationErrors = errors.filter((e: string) => 
      e.toLowerCase().includes('hydration') || e.toLowerCase().includes('hydrate')
    );
    
    console.log('Console errors:', errors);
    expect(hydrationErrors.length).toBe(0);
    
    // Verify chat UI loaded
    await expect(page.locator('select[aria-label="Preferred model"]')).toBeVisible({ timeout: 10000 });

    // Exactly one application shell: /chat once nested a second AppShell
    // (and sidebar) inside <main>.
    await expect(page.getByRole('complementary', { name: 'Primary' })).toHaveCount(1);
    await expect(page.getByRole('link', { name: 'Skip to content' })).toHaveCount(1);
  });

  test('2. Model and agent selectors load catalog data', async ({ page }) => {
    await login(page);
    
    // Wait for selectors to appear (not loading state)
    await expect(page.locator('select[aria-label="Preferred model"]')).toBeVisible({ timeout: 10000 });
    await expect(page.locator('select[aria-label="Preferred agent"]')).toBeVisible({ timeout: 10000 });
    
    // The loading placeholder is a disabled select; wait for the catalog.
    await expect(page.locator('select[aria-label="Preferred model"]')).toBeEnabled({ timeout: 10000 });
    await expect(page.locator('select[aria-label="Preferred agent"]')).toBeEnabled({ timeout: 10000 });

    // Verify options are populated (not just "Loading..." or "Automatic")
    const modelOptions = await page.locator('select[aria-label="Preferred model"] option').allTextContents();
    const agentOptions = await page.locator('select[aria-label="Preferred agent"] option').allTextContents();
    
    console.log('Model options:', modelOptions);
    console.log('Agent options:', agentOptions);
    
    // Should have at least "Automatic" and some models/agents
    expect(modelOptions.length).toBeGreaterThan(1);
    expect(agentOptions.length).toBeGreaterThan(1);
    
    // Should not be in loading state (no "Loading models..." option)
    expect(modelOptions).not.toContain('Loading models…');
    expect(agentOptions).not.toContain('Loading agents…');
  });

  test('3. Message recovery - no duplicate messages on reconnect', async ({ page }) => {
    await login(page);
    
    // Wait for selectors to load
    await expect(page.locator('select[aria-label="Preferred model"]')).toBeVisible({ timeout: 10000 });
    
    // Navigate away and back to simulate reconnect
    await page.goto('/');
    await page.waitForLoadState('networkidle');
    await page.goto('/chat');
    await page.waitForLoadState('networkidle');
    
    // Wait for reconnect and message recovery
    await page.waitForTimeout(2000);
    
    // Check for duplicate message errors
    const errors = (await page.evaluate(() => (window as unknown as { _errors: string[] })._errors)) as string[];
    const duplicateErrors = errors.filter((e: string) => 
      e.toLowerCase().includes('duplicate')
    );
    expect(duplicateErrors.length).toBe(0);
  });

  test('4. SSE authentication and reconnect behavior', async ({ page }) => {
    await login(page);
    await page.waitForTimeout(2000); // Wait for SSE connection
    
    // Check console for SSE-related errors
    const errors = (await page.evaluate(() => (window as unknown as { _errors: string[] })._errors)) as string[];
    const sseErrors = errors.filter((e: string) => 
      e.toLowerCase().includes('sse') || e.toLowerCase().includes('eventsource') || 
      e.toLowerCase().includes('stream') || e.toLowerCase().includes('401')
    );
    
    console.log('SSE-related errors:', sseErrors);
    expect(sseErrors.length).toBe(0);
  });

  test('5. Stream cleanup on navigation', async ({ page }) => {
    await login(page);
    await page.waitForTimeout(1000);
    
    // Navigate away - should clean up SSE
    await page.goto('/');
    await page.waitForLoadState('networkidle');
    await page.waitForTimeout(500);
    
    // No errors about stream cleanup
    const errors = (await page.evaluate(() => (window as unknown as { _errors: string[] })._errors)) as string[];
    const cleanupErrors = errors.filter((e: string) => 
      e.toLowerCase().includes('abort') || e.toLowerCase().includes('cleanup') || 
      e.toLowerCase().includes('unsubscribe')
    );
    expect(cleanupErrors.length).toBe(0);
  });
});

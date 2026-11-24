import { test, expect } from '@playwright/test';
import { watchPage } from './e2e-diagnostics';

test.describe('SSE E2E verification', () => {
  const TEST_USERNAME = `e2e_verify_${Date.now()}`;
  const TEST_PASS = 'testpass123456';
  const TEST_MESSAGE = 'E2E browser verification: respond with a short confirmation.';

  async function registerAndLogin(page: import('@playwright/test').Page) {
    await page.goto('/register');
    await page.waitForLoadState('networkidle');
    await page.fill('#username', TEST_USERNAME);
    await page.fill('#password', TEST_PASS);
    await page.click('button[type="submit"]');
    await page.waitForURL('**/chat**', { timeout: 30000 });
    await page.waitForLoadState('networkidle');
  }

  async function waitForNewAssistantMessage(page: import('@playwright/test').Page, beforeCount: number, timeout = 60000) {
    await page.waitForFunction(
      (beforeCount: number) => {
        const lines = document.querySelectorAll('.message-line');
        return lines.length > beforeCount;
      },
      beforeCount,
      { timeout }
    );
  }

  test('SSE message_update delivery and reload dedup', async ({ page }) => {
    const watch = watchPage(page);
    const errors: string[] = [];
    page.on('console', msg => {
      if (msg.type() === 'error') errors.push(`CONSOLE: ${msg.text()}`);
    });
    page.on('pageerror', error => errors.push(`PAGE: ${error.message}`));

    // 1. Register and authenticate
    await registerAndLogin(page);
    console.log('URL after login:', page.url());

    // 2. Create a new conversation
    await page.locator('button.new-chat-button').click();
    await page.waitForURL('**/chat/**', { timeout: 10000 });
    await page.waitForLoadState('networkidle');

    // 3. Chat input should be visible
    await expect(page.locator('textarea[aria-label="Message input"]')).toBeVisible({ timeout: 10000 });

    // 4. Submit a message
    await page.locator('textarea[aria-label="Message input"]').fill(TEST_MESSAGE);
    await page.click('button.send-button');

    // 5. Wait for assistant response via SSE (count goes from 1 user msg to 2 total)
    await page.waitForFunction(
      () => {
        const lines = document.querySelectorAll('.message-line');
        return lines.length >= 2;
      },
      { timeout: 60000 }
    );

    // 6. Verify assistant message is visible (non-user message bubble)
    const assistantMsg = page.locator('.message-line:not(.message-line-user)');
    await expect(assistantMsg).toBeVisible({ timeout: 10000 });

    // 7. Check no provider errors
    const providerErrors = errors.filter(e =>
      e.includes('WorkspaceProjectProvider') ||
      e.includes('useWorkspaceProject must be used within')
    );
    expect(providerErrors.length).toBe(0);

    // 8. Count messages before reload
    const beforeCount = await page.locator('.message-line').count();
    console.log('Messages before reload:', beforeCount);

    // 9. Reload the page
    await page.reload();
    // Wait for messages to reappear via REST + SSE reconnection
    await page.waitForFunction(
      () => {
        const lines = document.querySelectorAll('.message-line');
        return lines.length > 0;
      },
      { timeout: 30000 }
    );
    await page.waitForTimeout(2000);

    // 10. Confirm messages still appear after reload (no duplicates)
    const afterCount = await page.locator('.message-line').count();
    console.log('Messages after reload:', afterCount);
    expect(afterCount).toBe(beforeCount);
    expect(afterCount).toBeGreaterThan(0);

    // 11. Confirm at least one assistant message exists after reload
    const assistantAfter = page.locator('.message-line:not(.message-line-user)');
    await expect(assistantAfter).toBeVisible({ timeout: 10000 });

    // 12. No duplicate errors
    const duplicateErrors = errors.filter(e => e.toLowerCase().includes('duplicate'));
    expect(duplicateErrors.length).toBe(0);
    watch.assertClean();
  });
});

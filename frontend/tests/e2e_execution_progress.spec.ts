import { test, expect, type Page } from '@playwright/test';
import { watchPage } from './e2e-diagnostics';

/**
 * Live end-to-end check of durable execution history and live progress.
 * Needs the real backend (NEXT_PUBLIC_API_URL) with a working LLM provider:
 * it sends a real chat message that makes the agent call the calculator.
 */
test.describe('Execution progress E2E', () => {
  test.setTimeout(240_000);

  const USERNAME = `e2e_progress_${Date.now()}`;
  const PASSWORD = `pw-${Date.now()}-Progress!`;
  const PROMPT = 'Use the calculator tool to compute 48271 * 3917 + 12, then tell me the result. You must call the tool.';

  const steps = (page: Page) => page.locator('.execution-timeline .execution-step');
  const labels = (page: Page) => page.locator('.execution-timeline .execution-step-label').allTextContents();

  test('timeline shows live tool progress, survives a dropped connection, and reloads from history', async ({ page, context }) => {
    const watch = watchPage(page);
    const pageErrors: string[] = [];
    page.on('pageerror', error => pageErrors.push(error.message));

    await page.goto('/register');
    await page.waitForLoadState('networkidle');
    await page.fill('#username', USERNAME);
    await page.fill('#password', PASSWORD);
    await page.click('button[type="submit"]');
    await page.waitForURL('**/chat**', { timeout: 30_000 });

    await page.locator('button.new-chat-button').click();
    await page.waitForURL('**/chat/**', { timeout: 10_000 });
    const input = page.locator('textarea[aria-label="Message input"]');
    await expect(input).toBeVisible({ timeout: 10_000 });

    await page.locator('select[aria-label="Preferred agent"]').selectOption('general_agent');
    await input.fill(PROMPT);
    await page.click('button.send-button');

    // Live: the execution is visibly running before the answer exists.
    await expect(page.locator('.execution-step-label', { hasText: 'Running' })).toBeVisible({ timeout: 60_000 });
    await expect(page.locator('.execution-step-label', { hasText: /^Completed$/ })).toHaveCount(0);

    // Drop the connection while the execution is still in progress.
    await context.setOffline(true);
    await page.waitForTimeout(8_000);
    await context.setOffline(false);

    // After reconnecting, everything missed is replayed and the run finishes.
    await expect(page.locator('.execution-step-label', { hasText: /^Completed$/ })).toBeVisible({ timeout: 150_000 });
    await expect(page.locator('.message-line:not(.message-line-user) .message-text')).toContainText(/189[,.\s\\!]*077[,.\s\\!]*519/, { timeout: 30_000 });

    const live = await labels(page);
    console.log('Timeline after live run:', JSON.stringify(live));
    expect(live.slice(0, 3)).toEqual(['Queued', 'Agent Selected', 'Running']);
    expect(live).toContain('Tool Started');
    expect(live).toContain('Tool Completed');
    expect(live[live.length - 1]).toBe('Completed');
    expect(live.filter(l => l === 'Queued')).toHaveLength(1);
    expect(live.filter(l => l === 'Completed')).toHaveLength(1);
    expect(live.filter(l => l === 'Tool Started').length).toBe(live.filter(l => l === 'Tool Completed').length);
    await expect(page.locator('.execution-step-result').first()).toHaveText('189077519');
    await expect(page.locator('.execution-timeline .tool-badge').first()).toContainText('calculator');

    // Durable: a fresh page load rebuilds the same timeline from history.
    await page.reload();
    await expect(steps(page)).toHaveCount(live.length, { timeout: 30_000 });
    await page.waitForTimeout(2_000);
    expect(await labels(page)).toEqual(live);
    expect(await page.locator('.message-line').count()).toBe(2);

    await page.screenshot({ path: 'test-results/execution-progress-timeline.png', fullPage: true });
    expect(pageErrors).toEqual([]);
    watch.assertClean();
  });
});

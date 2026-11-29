import { expect, request as pwRequest, test, type Page } from '@playwright/test';

import { resolveE2eApiUrl } from './e2e-target';

// /chat auto-opens the newest conversation once the conversation list loads.
// That must never override a navigation the user started meanwhile: the App
// Router updates window.location only when a navigation commits, so a
// router.push issued while a sidebar navigation was still in flight used to
// win and send the user back to /chat/<id> (seen as the intermittent failure
// of uncertain-operation-resolution.spec.ts under host load).
//
// Deterministic: the list response is held until the user has clicked away,
// instead of depending on timing. Isolated API only (scripts/e2e_stack.sh).

const API = resolveE2eApiUrl(process.env);
const PASSWORD = 'testpass123-nav';
const LIST = /\/api\/v1\/conversations(\?[^/]*)?$/;

async function userWithConversation(): Promise<{ username: string; conversationId: number }> {
  const api = await pwRequest.newContext({ baseURL: API });
  const username = `pw_nav_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
  const reg = await api.post('/api/v1/auth/register', { data: { username, password: PASSWORD } });
  expect(reg.status(), await reg.text()).toBeLessThan(300);
  const login = await api.post('/api/v1/auth/login', { data: { username, password: PASSWORD } });
  const { access_token: token } = await login.json();
  const conv = await api.post('/api/v1/conversations', { headers: { Authorization: `Bearer ${token}` }, data: { title: 'nav race' } });
  expect(conv.status(), await conv.text()).toBeLessThan(300);
  const conversationId = (await conv.json()).id as number;
  await api.dispose();
  return { username, conversationId };
}

async function signIn(page: Page, username: string): Promise<void> {
  await page.goto('/login');
  await page.fill('#username', username);
  await page.fill('#password', PASSWORD);
  await page.locator('form:has(#username) button[type="submit"]').click();
  await page.waitForURL('**/chat**', { timeout: 20000 });
}

test('a sidebar navigation started while /chat loads its conversations is not overridden', async ({ page }) => {
  const { username } = await userWithConversation();
  await signIn(page, username);

  // Hold the next conversation-list GET until the user has navigated away.
  let release!: () => void;
  const released = new Promise<void>((resolve) => { release = resolve; });
  let held = false;
  let resolveHeld!: () => void;
  const listHeld = new Promise<void>((resolve) => { resolveHeld = resolve; });
  await page.route(LIST, async (route) => {
    if (route.request().method() !== 'GET' || held) return route.continue();
    held = true;
    resolveHeld();
    await released;
    await route.continue();
  });

  await page.goto('/chat');
  await listHeld;
  const listAnswered = page.waitForResponse((r) => LIST.test(new URL(r.url()).pathname + new URL(r.url()).search) && r.request().method() === 'GET');
  await page.getByRole('complementary', { name: 'Primary' }).getByRole('link', { name: 'Uncertain actions' }).click();
  release();

  // The held list has been answered (the old code's push fired right then)
  // and the operations view has loaded its own data.
  await listAnswered;
  await expect(page.getByRole('heading', { level: 1, name: 'Uncertain actions' })).toBeVisible({ timeout: 15000 });
  await expect(page.getByText('No actions with an uncertain outcome.')).toBeVisible({ timeout: 15000 });
  expect(new URL(page.url()).pathname).toBe('/operations');
  await expect(page.getByRole('heading', { level: 1, name: 'Uncertain actions' })).toBeVisible();
});

test('without a competing navigation, /chat still opens the newest conversation in place', async ({ page }) => {
  const { username, conversationId } = await userWithConversation();
  await signIn(page, username);
  // The conversation's history is fetched once it is open (the old code
  // pushed /chat/<id> in the same step that opened it).
  const opened = page.waitForResponse((r) => r.url().includes(`/api/v1/conversations/${conversationId}/messages?`), { timeout: 15000 });
  await page.goto('/chat');
  await opened;
  await expect(page.getByRole('heading', { level: 1, name: 'Select a conversation' })).toHaveCount(0);
  // State only: the URL is not rewritten behind the user's back.
  expect(new URL(page.url()).pathname).toBe('/chat');
});

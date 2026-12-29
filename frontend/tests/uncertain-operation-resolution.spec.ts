import { execFileSync } from 'node:child_process';
import path from 'node:path';

import { expect, request as pwRequest, test, type APIRequestContext, type Page } from '@playwright/test';

import { resolveE2eApiUrl } from './e2e-target';

// End-to-end journey of resolving an UNCERTAIN side-effecting operation,
// against an isolated API only (scripts/e2e_stack.sh, or the disposable image
// stack scripts/e2e_image_stack.sh with E2E_IMAGE_STACK_PROJECT set).
//
// The uncertain operation is seeded by scripts/e2e_seed_uncertain_op.sh, a
// CLI against the aiagent_e2e database (no seeding endpoint exists), for a
// disposable pw_* account this spec registers. Everything after the seed goes
// through the real browser UI or the real API.

const API = resolveE2eApiUrl(process.env);
const REPO = path.resolve(__dirname, '..', '..');
const SEED = path.join(REPO, 'scripts', 'e2e_seed_uncertain_op.sh');
const PASSWORD = 'testpass123-uop';
const BASE = '/api/v1/tool-operations';

type Seeded = { operation_id: number; execution_id: number; tool_id: string; secret: string };
type Account = { username: string; token: string; refresh: string };

const owners: string[] = [];

function fixture(...args: string[]): Record<string, unknown> {
  const out = execFileSync('bash', [SEED, ...args], { cwd: REPO, env: process.env, encoding: 'utf8', timeout: 120_000 });
  return JSON.parse(out.trim().split('\n').pop() as string) as Record<string, unknown>;
}

const seed = (owner: string) => fixture('seed', '--owner', owner) as unknown as Seeded;
const auditEntries = (owner: string, op: number) =>
  (fixture('audit', '--owner', owner, '--operation', String(op)).entries as { action: string; actor_user_id: number; outcome: string; decision_id: number }[]);

let api: APIRequestContext;

test.beforeAll(async () => {
  api = await pwRequest.newContext({ baseURL: API });
});

test.afterAll(async () => {
  // Only rows this spec seeded for its own pw_* accounts (see the script's guards).
  for (const owner of owners) fixture('cleanup', '--owner', owner);
  await api.dispose();
});

async function account(prefix: string): Promise<Account> {
  const username = `pw_uop_${prefix}_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
  const reg = await api.post('/api/v1/auth/register', { data: { username, password: PASSWORD } });
  expect(reg.status(), await reg.text()).toBeLessThan(300);
  owners.push(username);
  return login(username);
}

async function login(username: string): Promise<Account> {
  const res = await api.post('/api/v1/auth/login', { data: { username, password: PASSWORD } });
  expect(res.status(), await res.text()).toBe(200);
  const body = await res.json();
  return { username, token: body.access_token, refresh: body.refresh_token };
}

const auth = (a: Account, extra: Record<string, string> = {}) => ({ Authorization: `Bearer ${a.token}`, ...extra });

async function detail(a: Account, id: number) {
  const res = await api.get(`${BASE}/${id}`, { headers: auth(a) });
  expect(res.status()).toBe(200);
  return res.json();
}

async function signIn(page: Page, username: string): Promise<void> {
  await page.goto('/login');
  await page.fill('#username', username);
  await page.fill('#password', PASSWORD);
  await page.locator('form:has(#username) button[type="submit"]').click();
  await page.waitForURL('**/chat**', { timeout: 20000 });
}

function watchProblems(page: Page): string[] {
  const problems: string[] = [];
  // Expected refusals (404 for another user's operation, 409 on a lost race,
  // 401 on an expired session, aborted requests) log resource errors; real
  // page errors and hydration mismatches are still collected.
  page.on('console', (m) => {
    if (m.type() === 'error' && !/Failed to load resource|404|409|401|Not Found|net::ERR_FAILED/i.test(m.text())) problems.push(m.text());
  });
  page.on('pageerror', (e) => problems.push(e.message));
  return problems;
}

async function openOperation(page: Page, id: number): Promise<void> {
  await page.goto(`/operations#op-${id}`);
  await expect(page.getByRole('heading', { level: 1, name: 'Uncertain actions' })).toBeVisible({ timeout: 15000 });
  await expect(page.locator(`[aria-label="Operation ${id}"]`)).toBeVisible({ timeout: 15000 });
}

test('owner resolves an uncertain operation end to end; history, notification and isolation hold', async ({ page, browser }) => {
  const problems = watchProblems(page);
  const owner = await account('own');
  const op = seed(owner.username);
  const panel = page.locator(`[aria-label="Operation ${op.operation_id}"]`);

  // Notified once, through the real notification path, with a deep link.
  const notes = await (await api.get('/api/v1/notifications?limit=50', { headers: auth(owner) })).json();
  const mine = notes.filter((n: { resource_type: string; resource_id: number }) => n.resource_type === 'tool_operation' && n.resource_id === op.operation_id);
  expect(mine).toHaveLength(1);
  expect(mine[0].read_at).toBeNull();

  await signIn(page, owner.username);
  await page.goto('/notifications');
  await expect(page.getByText(`Check whether '${op.tool_id}' took effect`)).toBeVisible({ timeout: 15000 });
  await page.getByRole('link', { name: "Bu amalni ko'rib chiqish" }).click();
  await page.waitForURL(`**/operations#op-${op.operation_id}`);

  // Details and evidence, without the sealed arguments or the secret.
  await expect(panel.getByText('Outcome unknown')).toBeVisible({ timeout: 15000 });
  await expect(panel.getByText(op.tool_id, { exact: true })).toBeVisible();
  await expect(panel.getByText(`Chat execution #${op.execution_id}`, { exact: false })).toBeVisible();
  await expect(panel.getByText('the executor was lost while the external call was in flight')).toBeVisible();
  await expect(panel.getByText('e2e-recipient@example.invalid')).toBeVisible();
  await expect(panel.getByText('None: the call was interrupted before it recorded one.')).toBeVisible();
  await expect(panel.getByText('No decisions yet.')).toBeVisible();
  await expect(panel.getByText('This tool cannot check the external system; only you can confirm the outcome.')).toBeVisible();
  const html = await page.content();
  expect(html).not.toContain(op.secret);
  expect(html).not.toContain('arguments_sealed');
  const raw = await (await api.get(`${BASE}/${op.operation_id}`, { headers: auth(owner) })).text();
  expect(raw).not.toContain(op.secret);
  expect(raw).not.toMatch(/arguments_sealed|result_sealed/);
  await expect(page.getByRole('list', { name: 'Uncertain actions' })).toContainText(`#${op.operation_id}`);

  // Choose, cancel once, then confirm with a note.
  await panel.getByRole('button', { name: 'It took effect' }).click();
  await expect(panel.getByRole('alertdialog')).toContainText('Record “It took effect”?');
  await panel.getByRole('button', { name: 'Cancel' }).click();
  await expect(panel.getByRole('alertdialog')).toHaveCount(0);
  await panel.getByLabel('Note (optional)').fill('Checked the provider dashboard: delivered.');
  await panel.getByRole('button', { name: 'It took effect' }).click();
  const keys: string[] = [];
  page.on('request', (r) => { if (r.url().endsWith(`${BASE}/${op.operation_id}/resolve`)) keys.push(r.headers()['idempotency-key']); });
  await panel.getByRole('alertdialog').getByRole('button', { name: 'Confirm' }).click();

  const assertSettled = async () => {
    await expect(panel.getByText('Confirmed by you: took effect')).toBeVisible({ timeout: 15000 });
    const history = panel.getByRole('list', { name: 'Decision history' }).getByRole('listitem');
    await expect(history).toHaveCount(1);
    await expect(history.first()).toContainText('You recorded: took effect');
    await expect(history.first()).toContainText('confirmed by you');
    await expect(history.first()).toContainText('attempt 1');
    await expect(history.first()).toContainText('Note: Checked the provider dashboard: delivered.');
    await expect(panel.getByRole('button', { name: /It took effect|It did not take effect|Still unknown|Confirm/ })).toHaveCount(0);
    await expect(page.getByRole('list', { name: 'Settled actions' })).toContainText(`#${op.operation_id}`);
    await expect(page.getByText('No actions with an uncertain outcome.')).toBeVisible();
  };
  await assertSettled();
  expect(keys).toHaveLength(1);

  // Refresh and revisit: the same single decision.
  await page.reload();
  await assertSettled();
  await page.goto('/chat');
  await page.getByRole('complementary', { name: 'Primary' }).getByRole('link', { name: 'Uncertain actions' }).click();
  await page.getByRole('list', { name: 'Settled actions' }).getByRole('button', { name: new RegExp(`#${op.operation_id}`) }).click();
  await assertSettled();

  const settled = await detail(owner, op.operation_id);
  expect(settled.status).toBe('completed');
  expect(settled.resolution).toBe('user_confirmed_completed');
  expect(settled.resolution_kind).toBe('owner_confirmed');
  expect(settled.decisions).toHaveLength(1);

  // Duplicate submission: the same key replays the first answer; a new key
  // after the final decision is refused. Still exactly one decision.
  const replay = await api.post(`${BASE}/${op.operation_id}/resolve`, {
    headers: auth(owner, { 'Idempotency-Key': keys[0] }), data: { outcome: 'confirmed_applied', note: 'Checked the provider dashboard: delivered.' },
  });
  expect(replay.status()).toBe(200);
  expect((await replay.json()).decisions).toHaveLength(1);
  const again = await api.post(`${BASE}/${op.operation_id}/resolve`, {
    headers: auth(owner, { 'Idempotency-Key': 'pw-uop-second-attempt' }), data: { outcome: 'confirmed_applied' },
  });
  expect(again.status()).toBe(409);
  expect((await detail(owner, op.operation_id)).decisions).toHaveLength(1);
  // One audit entry, by the owner, for the one decision.
  const me = await (await api.get('/api/v1/auth/me', { headers: auth(owner) })).json();
  const audit = auditEntries(owner.username, op.operation_id);
  expect(audit).toEqual([{ action: 'tool_operation.resolved', actor_user_id: me.id, outcome: 'applied', decision_id: settled.decisions[0].id }]);

  // Notification state after resolution: still the one notification (no
  // new uncertainty notice); its link opens the settled, read-only record.
  const after = await (await api.get('/api/v1/notifications?limit=50', { headers: auth(owner) })).json();
  expect(after.filter((n: { resource_type: string }) => n.resource_type === 'tool_operation')).toHaveLength(1);
  await page.goto('/notifications');
  await page.getByRole('link', { name: "Bu amalni ko'rib chiqish" }).click();
  await assertSettled();

  // A different user can neither view nor resolve it.
  const intruder = await account('other');
  expect((await api.get(`${BASE}/${op.operation_id}`, { headers: auth(intruder) })).status()).toBe(404);
  expect((await api.post(`${BASE}/${op.operation_id}/resolve`, {
    headers: auth(intruder, { 'Idempotency-Key': 'pw-uop-intruder-key000000' }), data: { outcome: 'confirmed_not_applied' },
  })).status()).toBe(404);
  expect((await api.post(`${BASE}/${op.operation_id}/reconcile`, { headers: auth(intruder) })).status()).toBe(404);
  const listed = await (await api.get(BASE, { headers: auth(intruder) })).json();
  expect(listed).toEqual([]);
  const other = await browser.newContext();
  const otherPage = await other.newPage();
  await signIn(otherPage, intruder.username);
  await otherPage.goto(`/operations#op-${op.operation_id}`);
  await expect(otherPage.getByText('Operation not found')).toBeVisible({ timeout: 15000 });
  await expect(otherPage.getByRole('button', { name: 'It took effect' })).toHaveCount(0);
  expect(await otherPage.content()).not.toContain(op.tool_id + '</strong>');
  await other.close();
  expect((await detail(owner, op.operation_id)).decisions).toHaveLength(1);

  expect(problems).toEqual([]);
});

test('an unresolved decision keeps the operation visibly uncertain', async ({ page }) => {
  const problems = watchProblems(page);
  const owner = await account('unres');
  const op = seed(owner.username);
  await signIn(page, owner.username);
  await openOperation(page, op.operation_id);
  const panel = page.locator(`[aria-label="Operation ${op.operation_id}"]`);
  await panel.getByLabel('Note (optional)').fill('Provider support has not answered yet.');
  await panel.getByRole('button', { name: 'Still unknown' }).click();

  const check = async () => {
    const history = panel.getByRole('list', { name: 'Decision history' }).getByRole('listitem');
    await expect(history).toHaveCount(1, { timeout: 15000 });
    await expect(history.first()).toContainText('You recorded: still unknown');
    await expect(history.first()).toContainText('Note: Provider support has not answered yet.');
    await expect(panel.getByText('Outcome unknown')).toBeVisible();
    await expect(panel.getByRole('button', { name: 'It took effect' })).toBeVisible();
    await expect(page.getByRole('list', { name: 'Uncertain actions' })).toContainText(`#${op.operation_id}`);
    await expect(page.getByText('Nothing settled yet.')).toBeVisible();
  };
  await check();
  await page.reload();
  await check();
  const d = await detail(owner, op.operation_id);
  expect(d.status).toBe('uncertain');
  expect(d.resolution).toBeNull();
  expect(d.decisions.map((x: { outcome: string }) => x.outcome)).toEqual(['unresolved']);

  // A final decision is still possible afterwards (same episode).
  await panel.getByRole('button', { name: 'It did not take effect' }).click();
  await panel.getByRole('alertdialog').getByRole('button', { name: 'Confirm' }).click();
  await expect(panel.getByText('Confirmed by you: did not take effect')).toBeVisible({ timeout: 15000 });
  await expect(panel.getByRole('list', { name: 'Decision history' }).getByRole('listitem')).toHaveCount(2);
  expect((await detail(owner, op.operation_id)).status).toBe('failed');
  expect(problems).toEqual([]);
});

test('an expired session cannot resolve; the operation stays uncertain', async ({ page }) => {
  const problems = watchProblems(page);
  const owner = await account('exp');
  const op = seed(owner.username);
  await signIn(page, owner.username);
  await openOperation(page, op.operation_id);
  const panel = page.locator(`[aria-label="Operation ${op.operation_id}"]`);
  await panel.getByRole('button', { name: 'It did not take effect' }).click();

  // End the browser's session server-side: revoke its access token (logout)
  // and spend its refresh token (rotation makes the stored one invalid).
  const stored = await page.evaluate(() => ({
    access: sessionStorage.getItem('ai_agent_platform_access_token') as string,
    refresh: sessionStorage.getItem('ai_agent_platform_refresh_token') as string,
  }));
  expect((await api.post('/api/v1/auth/logout', { headers: { Authorization: `Bearer ${stored.access}` } })).status()).toBe(204);
  expect((await api.post('/api/v1/auth/refresh', { data: { refresh_token: stored.refresh } })).status()).toBe(200);

  await panel.getByRole('alertdialog').getByRole('button', { name: 'Confirm' }).click();
  await expect(page.getByText('Your session has ended. Sign in again to continue.').first()).toBeVisible({ timeout: 15000 });
  const fresh = await login(owner.username);
  const d = await detail(fresh, op.operation_id);
  expect(d.status).toBe('uncertain');
  expect(d.decisions).toEqual([]);
  expect(auditEntries(owner.username, op.operation_id)).toEqual([]);

  // Signing in again, the operation is still open and can be resolved.
  await page.evaluate(() => sessionStorage.clear());
  await signIn(page, owner.username);
  await openOperation(page, op.operation_id);
  await expect(panel.getByText('Outcome unknown')).toBeVisible();
  await expect(panel.getByText('No decisions yet.')).toBeVisible();
  expect(problems).toEqual([]);
});

test('a lost response is retried safely with the same Idempotency-Key', async ({ page }) => {
  const problems = watchProblems(page);
  const owner = await account('net');
  const op = seed(owner.username);
  await signIn(page, owner.username);
  await openOperation(page, op.operation_id);
  const panel = page.locator(`[aria-label="Operation ${op.operation_id}"]`);

  // First attempt reaches the server and is recorded, but the browser never
  // sees the answer (connection dropped on the way back).
  const keys: string[] = [];
  let dropped = false;
  await page.route(`**${BASE}/${op.operation_id}/resolve`, async (route) => {
    keys.push(route.request().headers()['idempotency-key']);
    if (!dropped) {
      dropped = true;
      await route.fetch();
      await route.abort('connectionreset');
      return;
    }
    await route.continue();
  });
  await panel.getByRole('button', { name: 'It did not take effect' }).click();
  await panel.getByRole('alertdialog').getByRole('button', { name: 'Confirm' }).click();
  // The UI does not claim success; the confirmation stays open for a retry.
  await expect(panel.getByRole('alertdialog')).toBeVisible();
  await expect(panel.getByRole('alert').first()).toBeVisible({ timeout: 15000 });
  await expect(panel.getByText('Confirmed by you: did not take effect')).toHaveCount(0);
  // Server side it was recorded exactly once.
  expect((await detail(owner, op.operation_id)).decisions).toHaveLength(1);

  await panel.getByRole('alertdialog').getByRole('button', { name: 'Confirm' }).click();
  await expect(panel.getByText('Confirmed by you: did not take effect')).toBeVisible({ timeout: 15000 });
  expect(keys).toHaveLength(2);
  expect(keys[0]).toMatch(/^op-[A-Za-z0-9_-]+$/);
  expect(keys[1]).toBe(keys[0]);
  const d = await detail(owner, op.operation_id);
  expect(d.status).toBe('failed');
  expect(d.resolution).toBe('user_confirmed_not_executed');
  expect(d.decisions).toHaveLength(1);
  await expect(panel.getByRole('list', { name: 'Decision history' }).getByRole('listitem')).toHaveCount(1);
  expect(auditEntries(owner.username, op.operation_id)).toHaveLength(1);
  expect(problems.filter((p) => !/ERR_CONNECTION_RESET|Failed to fetch/i.test(p))).toEqual([]);
});

test('concurrent and conflicting resolutions: exactly one wins, the other is refused and shown', async ({ page }) => {
  const problems = watchProblems(page);
  const owner = await account('race');

  // API race: two different decisions at once, different keys.
  const a = seed(owner.username);
  const [r1, r2] = await Promise.all([
    api.post(`${BASE}/${a.operation_id}/resolve`, { headers: auth(owner, { 'Idempotency-Key': 'pw-uop-race-a-key000000' }), data: { outcome: 'confirmed_applied' } }),
    api.post(`${BASE}/${a.operation_id}/resolve`, { headers: auth(owner, { 'Idempotency-Key': 'pw-uop-race-b-key000000' }), data: { outcome: 'confirmed_not_applied' } }),
  ]);
  expect([r1.status(), r2.status()].sort()).toEqual([200, 409]);
  const da = await detail(owner, a.operation_id);
  expect(da.decisions).toHaveLength(1);
  expect(['completed', 'failed']).toContain(da.status);

  // UI race: the page is open on an uncertain operation, another session
  // settles it first; the owner's late confirmation is refused and the page
  // then shows the decision that won.
  const b = seed(owner.username);
  await signIn(page, owner.username);
  await openOperation(page, b.operation_id);
  const panel = page.locator(`[aria-label="Operation ${b.operation_id}"]`);
  await panel.getByRole('button', { name: 'It took effect' }).click();
  const elsewhere = await login(owner.username);
  expect((await api.post(`${BASE}/${b.operation_id}/resolve`, {
    headers: auth(elsewhere, { 'Idempotency-Key': 'pw-uop-other-tab' }), data: { outcome: 'confirmed_not_applied', note: 'from another tab' },
  })).status()).toBe(200);
  await panel.getByRole('alertdialog').getByRole('button', { name: 'Confirm' }).click();
  await expect(panel.getByText(/resolved by another decision|uncertain can be resolved/i)).toBeVisible({ timeout: 15000 });
  await page.reload();
  await expect(panel.getByText('Confirmed by you: did not take effect')).toBeVisible({ timeout: 15000 });
  await expect(panel.getByRole('list', { name: 'Decision history' }).getByRole('listitem')).toHaveCount(1);
  await expect(panel.getByText('Note: from another tab')).toBeVisible();
  expect((await detail(owner, b.operation_id)).decisions).toHaveLength(1);
  expect(problems).toEqual([]);
});

test('invalid and unauthorized resolutions are refused without a decision', async () => {
  const owner = await account('inv');
  const op = seed(owner.username);
  const post = (data: unknown, headers: Record<string, string>) => api.post(`${BASE}/${op.operation_id}/resolve`, { headers, data });

  expect((await post({ outcome: 'bogus' }, auth(owner, { 'Idempotency-Key': 'pw-uop-bad-1-key000000' }))).status()).toBe(422);
  expect((await post({}, auth(owner, { 'Idempotency-Key': 'pw-uop-bad-2-key000000' }))).status()).toBe(422);
  expect((await post({ outcome: 'confirmed_applied', note: 'x'.repeat(501) }, auth(owner, { 'Idempotency-Key': 'pw-uop-bad-3-key000000' }))).status()).toBe(422);
  expect((await post({ outcome: 'confirmed_applied' }, auth(owner, { 'Idempotency-Key': 'bad key with spaces!' }))).status()).toBe(422);
  expect((await post({ outcome: 'confirmed_applied' }, {})).status()).toBe(401);
  expect((await post({ outcome: 'confirmed_applied' }, { Authorization: 'Bearer not-a-token' })).status()).toBe(401);
  expect((await api.post(`${BASE}/2147483647/resolve`, { headers: auth(owner, { 'Idempotency-Key': 'pw-uop-bad-4-key000000' }), data: { outcome: 'confirmed_applied' } })).status()).toBe(404);
  expect((await api.post(`${BASE}/0/resolve`, { headers: auth(owner), data: { outcome: 'confirmed_applied' } })).status()).toBe(422);

  // Reconcile is honest about a tool that cannot check: unresolved, still uncertain.
  const rec = await api.post(`${BASE}/${op.operation_id}/reconcile`, { headers: auth(owner, { 'Idempotency-Key': 'pw-uop-rec-key000000' }) });
  expect(rec.status()).toBe(200);
  const body = await rec.json();
  expect(body.status).toBe('uncertain');
  expect(body.decisions.map((d: { actor: string; outcome: string; verified: boolean }) => [d.actor, d.outcome, d.verified]))
    .toEqual([['reconciliation', 'unresolved', false]]);

  // A key reused for a different decision is a conflict, not a second decision.
  expect((await post({ outcome: 'confirmed_applied' }, auth(owner, { 'Idempotency-Key': 'pw-uop-rec-key000000' }))).status()).toBe(409);
  const d = await detail(owner, op.operation_id);
  expect(d.status).toBe('uncertain');
  expect(d.decisions).toHaveLength(1);
});

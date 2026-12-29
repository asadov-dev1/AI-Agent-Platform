import { execFileSync } from 'node:child_process';
import path from 'node:path';

import { expect, request as pwRequest, test, type APIRequestContext, type Page } from '@playwright/test';

import { watchPage } from './e2e-diagnostics';
import { resolveE2eApiUrl } from './e2e-target';

// Dedicated browser smoke test for the Super Admin control center and the
// OAuth integration callback page, against the isolated E2E stack.
//
// Superadmin is granted by scripts/e2e_seed_superadmin.sh (the API
// deliberately has no route for that); all other state is created through
// the real API and all UI assertions go through the real browser. The OAuth
// token endpoint uses a reserved .invalid hostname: the backend safely
// rejects it without outbound network access. The success branch of the
// callback page is exercised with the callback POST answered at the browser
// boundary (the hardened connector refuses non-public hosts by design).

const API = resolveE2eApiUrl(process.env);
const REPO = path.resolve(__dirname, '..', '..');
const SEED_SUPERADMIN = path.join(REPO, 'scripts', 'e2e_seed_superadmin.sh');
const PASSWORD = 'testpass123-sa';
const AUTH_HOST = 'auth.oauth-smoke.invalid';
const API_HOST = 'api.oauth-smoke.invalid';
const LISTING_NAME = 'Smoke OAuth Integration';

type Account = { username: string; token: string };

const auth = (account: Account) => ({ Authorization: `Bearer ${account.token}` });

let api: APIRequestContext;
let admin: Account;
let buyer: Account;
let listingId: number;
let installId: number;
let publisherDisplay: string;

async function register(username: string): Promise<void> {
  const res = await api.post('/api/v1/auth/register', { data: { username, password: PASSWORD } });
  expect(res.status(), await res.text()).toBeLessThan(300);
}

async function login(username: string): Promise<Account> {
  const res = await api.post('/api/v1/auth/login', { data: { username, password: PASSWORD } });
  expect(res.status(), await res.text()).toBe(200);
  const body = await res.json();
  return { username, token: body.access_token };
}

function promoteToSuperadmin(username: string): void {
  const out = execFileSync('bash', [SEED_SUPERADMIN, '--username', username], {
    cwd: REPO,
    env: process.env,
    encoding: 'utf8',
    timeout: 120_000,
  });
  // The wrapper may emit compose/psql lines before the script's JSON result.
  const line = out.trim().split('\n').pop() as string;
  expect(JSON.parse(line)).toEqual({ username, role: 'superadmin' });
}

async function signIn(page: Page, username: string): Promise<void> {
  await page.goto('/login');
  await page.fill('#username', username);
  await page.fill('#password', PASSWORD);
  await page.locator('form:has(#username) button[type="submit"]').click();
  await page.waitForURL('**/chat**', { timeout: 30000 });
}

test.beforeAll(async () => {
  api = await pwRequest.newContext({ baseURL: API });
  const stamp = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;

  const adminUsername = `pw_sa_adm_${stamp}`;
  await register(adminUsername);
  promoteToSuperadmin(adminUsername);
  admin = await login(adminUsername);

  const publisherUsername = `pw_sa_pub_${stamp}`;
  await register(publisherUsername);
  const publisher = await login(publisherUsername);

  const buyerUsername = `pw_sa_buy_${stamp}`;
  await register(buyerUsername);
  buyer = await login(buyerUsername);

  const publisherSlug = `smoke-pub-${stamp}`;
  publisherDisplay = `Smoke Publisher ${stamp}`;
  const pub = await api.post('/api/v1/publisher', {
    headers: auth(publisher),
    data: { slug: publisherSlug, display_name: publisherDisplay },
  });
  expect(pub.status(), await pub.text()).toBe(201);

  const listingSlug = `smoke-oauth-${stamp}`;
  const listing = await api.post('/api/v1/publisher/listings', {
    headers: auth(publisher),
    data: {
      kind: 'integration', slug: listingSlug, name: LISTING_NAME,
      summary: 'OAuth integration for browser smoke tests',
      category: 'productivity', tags: ['oauth'],
    },
  });
  expect(listing.status(), await listing.text()).toBe(201);
  listingId = (await listing.json()).id;

  const capabilities = [
    `network:${API_HOST}`, `network:${AUTH_HOST}`, 'oauth:read', 'secret:credentials',
  ];
  const content = {
    base_url: `https://${API_HOST}/v1`,
    auth: {
      type: 'oauth2', header: 'Authorization', prefix: 'Bearer ',
      oauth: {
        authorize_url: `https://${AUTH_HOST}/authorize`,
        token_url: `https://${AUTH_HOST}/token`,
        scopes: ['read'],
      },
    },
    health_check: { path: '/me', expected_status: [200] },
  };

  const version = await api.post(`/api/v1/publisher/listings/${listingId}/versions`, {
    headers: auth(publisher),
    data: { version: '1.0.0', capabilities, content },
  });
  expect(version.status(), await version.text()).toBe(201);
  const versionId = (await version.json()).id;

  const submitted = await api.post(`/api/v1/publisher/listings/${listingId}/versions/${versionId}/submit`, {
    headers: auth(publisher),
  });
  expect(submitted.status(), await submitted.text()).toBe(200);

  const review = await api.post(`/api/v1/admin/marketplace/versions/${versionId}/review`, {
    headers: auth(admin),
    data: { approve: true, note: 'smoke approved' },
  });
  expect(review.status(), await review.text()).toBe(200);

  const install = await api.post(`/api/v1/marketplace/listings/${listingId}/install`, {
    headers: auth(buyer),
    data: { accept_capabilities: capabilities, config: {} },
  });
  expect(install.status(), await install.text()).toBe(201);
  installId = (await install.json()).id;
});

test.afterAll(async () => {
  await api.dispose();
});

test('super admin console loads dashboard, marketplace moderation and billing', async ({ page }) => {
  const watch = watchPage(page);
  await signIn(page, admin.username);

  const nav = page.getByRole('complementary', { name: 'Primary' });
  const superAdminLink = nav.getByRole('link', { name: 'Super Admin' });
  await expect(superAdminLink).toBeVisible({ timeout: 15000 });
  await superAdminLink.click();
  await page.waitForURL('**/super-admin', { timeout: 20000 });

  await expect(page.getByText('Super Admin Control Center')).toBeVisible({ timeout: 15000 });
  await expect(page.getByRole('heading', { level: 1, name: 'Dashboard' })).toBeVisible();
  await expect(page.getByText('Users (active)')).toBeVisible({ timeout: 15000 });
  await expect(page.getByText('Live system health')).toBeVisible();

  // Marketplace section: publisher row loads and moderation goes through the
  // confirm dialog (reason is required) into the real backend.
  await page.getByRole('tab', { name: 'Marketplace' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Marketplace' })).toBeVisible();
  const publisherRow = page.locator('tr', { hasText: publisherDisplay });
  await expect(publisherRow).toBeVisible({ timeout: 15000 });
  await expect(publisherRow.getByText('unverified', { exact: true })).toBeVisible();

  await publisherRow.getByRole('button', { name: 'Tasdiqlash' }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText(`Nashriyotchini tasdiqlash: ${publisherDisplay}`)).toBeVisible();
  const confirm = dialog.getByRole('button', { name: 'Tasdiqlash' });
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/Reason/).fill('ab');
  await expect(confirm).toBeDisabled();
  await dialog.getByLabel(/Reason/).fill('smoke verify');
  await expect(confirm).toBeEnabled();
  await confirm.click();
  await expect(dialog).toBeHidden({ timeout: 15000 });
  await expect(page.getByText('Nashriyotchi yangilandi.')).toBeVisible({ timeout: 15000 });
  await expect(publisherRow.getByText('verified', { exact: true })).toBeVisible({ timeout: 15000 });

  const publishers = await api.get('/api/v1/admin/marketplace/publishers?limit=100', { headers: auth(admin) });
  expect(publishers.status()).toBe(200);
  const stored = (await publishers.json()).find(
    (entry: { display_name: string; verified: boolean }) => entry.display_name === publisherDisplay,
  );
  expect(stored?.verified).toBe(true);

  // Billing section: the wired SaBilling component renders plans/accounts.
  await page.getByRole('tab', { name: 'Billing' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Billing' })).toBeVisible();
  await expect(page.getByRole('heading', { level: 2, name: 'Tariflar' })).toBeVisible({ timeout: 15000 });
  await expect(page.getByRole('heading', { level: 2, name: "Obunani qo'lda tayinlash" })).toBeVisible();
  await expect(page.getByRole('heading', { level: 2, name: 'Hisoblar' })).toBeVisible();
  await expect(page.locator('table.sa-table').first().getByRole('cell', { name: 'Free', exact: true })).toBeVisible({ timeout: 15000 });
  await expect(page.getByRole('button', { name: 'Tahrirlash' }).first()).toBeEnabled();

  watch.assertClean();
});

test('oauth integration: credentials, real start/state, callback error and success UI', async ({ page }) => {
  // The real callback with the unreachable .invalid token host returns 409,
  // which Chromium logs as a resource error; no other noise is allowed.
  const watch = watchPage(page, [/409/]);
  await signIn(page, buyer.username);

  const nav = page.getByRole('complementary', { name: 'Primary' });
  await expect(nav.getByRole('link', { name: 'Integrations' })).toBeVisible();
  await expect(nav.getByRole('link', { name: 'Super Admin' })).toHaveCount(0);
  await page.goto('/super-admin');
  await expect(page.getByRole('heading', { level: 1, name: 'Access denied' })).toBeVisible({ timeout: 15000 });

  await page.goto('/integrations');
  await expect(page.getByRole('heading', { level: 1, name: 'Integratsiyalar' })).toBeVisible({ timeout: 15000 });
  const card = page.locator('.panel-card', { hasText: LISTING_NAME });
  await expect(card.getByLabel('Client ID')).toBeVisible({ timeout: 15000 });
  await card.getByLabel('Client ID').fill('smoke-client-id');
  await card.getByLabel('Client Secret').fill('smoke-client-secret');
  const save = card.getByRole('button', { name: 'Saqlash' });
  await expect(save).toBeEnabled();
  await save.click();
  await expect(card.getByRole('status')).toContainText('OAuth', { timeout: 15000 });

  const connRes = await api.get(`/api/v1/integrations/${installId}`, { headers: auth(buyer) });
  expect(connRes.status()).toBe(200);
  const connText = await connRes.text();
  expect(connText).not.toContain('smoke-client-secret');
  expect(JSON.parse(connText)).toMatchObject({ auth_type: 'oauth2', connected: false });
  expect(typeof JSON.parse(connText).hint).toBe('string');

  const baseOrigin = new URL(page.url()).origin;
  const redirectUri = `${baseOrigin}/integrations/callback`;
  const authorizeUrls: string[] = [];
  await page.route(`https://${AUTH_HOST}/**`, async (route) => {
    const url = route.request().url();
    authorizeUrls.push(url);
    const state = new URL(url).searchParams.get('state') ?? '';
    await route.fulfill({
      status: 302,
      headers: { location: `${redirectUri}?code=smoke-code&state=${encodeURIComponent(state)}` },
    });
  });

  // First connect: the callback page reaches the REAL API. The .invalid token
  // host makes the backend refuse the exchange; the page shows the error and
  // clears the pending install marker.
  const connect = card.getByRole('button', { name: 'OAuth orqali ulash' });
  await expect(connect).toBeEnabled();
  await connect.click();
  await page.waitForURL('**/integrations/callback**', { timeout: 15000 });
  await expect(page.getByRole('heading', { level: 1, name: 'OAuth ulanishi' })).toBeVisible();
  await expect(page.locator('.state-error')).toContainText(/Token endpoint unreachable/i, { timeout: 20000 });
  expect(await page.evaluate(() => sessionStorage.getItem('pending_oauth_install_id'))).toBeNull();

  await page.getByRole('link', { name: 'Ortga' }).click();
  await page.waitForURL('**/integrations', { timeout: 15000 });
  const cardAgain = page.locator('.panel-card', { hasText: LISTING_NAME });
  await expect(cardAgain.getByLabel('Client ID')).toBeVisible({ timeout: 15000 });
  await expect(cardAgain.getByRole('button', { name: 'OAuth orqali ulash' })).toBeEnabled();

  // Second connect: answer the callback POST at the browser boundary to
  // exercise the success branch (connected credentials + cleaned URL/marker).
  const callbackUrl = `${API}/api/v1/integrations/${installId}/oauth/callback`;
  const corsHeaders = {
    'access-control-allow-origin': baseOrigin,
    'access-control-allow-methods': 'POST, OPTIONS',
    'access-control-allow-headers': 'authorization, content-type',
  };
  let callbackBody: Record<string, unknown> | null = null;
  let callbackAuth = '';
  await page.route(callbackUrl, async (route) => {
    const request = route.request();
    if (request.method() === 'OPTIONS') {
      await route.fulfill({ status: 204, headers: corsHeaders });
      return;
    }
    callbackAuth = request.headers().authorization ?? '';
    callbackBody = request.postDataJSON() as Record<string, unknown>;
    await route.fulfill({
      status: 200,
      headers: { ...corsHeaders, 'content-type': 'application/json' },
      body: JSON.stringify({
        install_id: installId, auth_type: 'oauth2', connected: true, hint: '…cret',
        expires_at: null, health_status: null, health_checked_at: null, health_detail: null,
      }),
    });
  });

  await cardAgain.getByRole('button', { name: 'OAuth orqali ulash' }).click();
  await page.waitForURL('**/integrations/callback**', { timeout: 15000 });
  await expect(page.locator('.sa-notice[role="status"]')).toContainText(/muvaffaqiyatli/i, { timeout: 15000 });
  await expect(page.getByRole('link', { name: 'Ortga' })).toHaveAttribute('href', '/integrations');
  expect(await page.evaluate(() => sessionStorage.getItem('pending_oauth_install_id'))).toBeNull();
  expect(new URL(page.url()).search).toBe('');

  expect(authorizeUrls).toHaveLength(2);
  for (const authorize of authorizeUrls) {
    const parsed = new URL(authorize);
    expect(parsed.protocol).toBe('https:');
    expect(parsed.host).toBe(AUTH_HOST);
    expect(parsed.pathname).toBe('/authorize');
    expect(parsed.searchParams.get('response_type')).toBe('code');
    expect(parsed.searchParams.get('client_id')).toBe('smoke-client-id');
    expect(parsed.searchParams.get('redirect_uri')).toBe(redirectUri);
    expect(parsed.searchParams.get('scope')).toBe('read');
    expect(parsed.searchParams.get('state')).toBeTruthy();
    expect(authorize).not.toContain('smoke-client-secret');
  }

  const secondState = new URL(authorizeUrls[1]).searchParams.get('state');
  expect(callbackBody).not.toBeNull();
  expect(callbackBody).toMatchObject({ code: 'smoke-code', state: secondState, redirect_uri: redirectUri });
  expect(callbackAuth).toMatch(/^Bearer \S+/);

  watch.assertClean();
});

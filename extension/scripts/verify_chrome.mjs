// Real-browser verification of dist/chrome in a disposable Chromium profile
// against the ISOLATED E2E API (scripts/e2e_stack.sh, loopback only).
//
//   node extension/scripts/verify_chrome.mjs http://127.0.0.1:8110
//
// Uses Playwright's Chromium (branded Google Chrome ignores --load-extension).
// Creates a throwaway platform user on the isolated stack; never prints keys.
import { createRequire } from 'node:module';
import { cpSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const require = createRequire(resolve(here, '../../frontend/package.json'));
const { chromium } = require('playwright');

const API = process.argv[2] ?? 'http://127.0.0.1:8110';
const u = new URL(API);
if (!['127.0.0.1', 'localhost'].includes(u.hostname) || u.port === '8001') throw new Error('refusing: isolated loopback API only');
const DIST = resolve(here, '../dist/chrome');
// Headless automation cannot click Chromium's native permission bubble. The
// verification copy differs from dist/chrome ONLY by pre-granting the one
// loopback API origin (host_permissions), so permissions.request() resolves
// without the prompt. Everything else is the built artifact byte for byte.
const EXT = mkdtempSync(join(tmpdir(), 'ext-chrome-build-'));
cpSync(DIST, EXT, { recursive: true });
const mf = JSON.parse(readFileSync(join(EXT, 'manifest.json'), 'utf8'));
mf.host_permissions = [`${u.origin}/*`];
writeFileSync(join(EXT, 'manifest.json'), JSON.stringify(mf));
const results = [];
const check = (name, ok, detail = '') => { results.push({ name, ok }); console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` — ${detail}` : ''}`); };

async function apiCall(path, { method = 'GET', token, body } = {}) {
  const r = await fetch(`${API}${path}`, { method, headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) }, body: body && JSON.stringify(body) });
  const text = await r.text();
  return { status: r.status, data: text ? JSON.parse(text) : null };
}

const username = `extverify_${Date.now()}`;
const password = `Ext-verify-${Math.random().toString(36).slice(2)}-Aa1!`;
await apiCall('/api/v1/auth/register', { method: 'POST', body: { username, password } });
const token = (await apiCall('/api/v1/auth/login', { method: 'POST', body: { username, password } })).data.access_token;
check('throwaway user registered and logged in on the isolated API', Boolean(token));

const profile = mkdtempSync(join(tmpdir(), 'ext-chrome-profile-'));
const ctx = await chromium.launchPersistentContext(profile, {
  headless: true, channel: 'chromium', args: [`--disable-extensions-except=${EXT}`, `--load-extension=${EXT}`],
});
try {
  let [sw] = ctx.serviceWorkers();
  sw ??= await ctx.waitForEvent('serviceworker');
  const extId = new URL(sw.url()).host;
  const base = `chrome-extension://${extId}`;
  console.log(`browser ${ctx.browser()?.version() ?? '(persistent)'}; extension id ${extId}`);
  check('extension loads; MV3 service worker running', sw.url().endsWith('/background.js'));
  const manifest = await sw.evaluate(() => chrome.runtime.getManifest());
  const shipped = JSON.parse(readFileSync(join(DIST, 'manifest.json'), 'utf8'));
  check('shipped manifest has no static host permissions', !shipped.host_permissions?.length, JSON.stringify(shipped.permissions));
  const storage = (keys) => sw.evaluate((k) => chrome.storage.local.get(k), keys);

  // --- authentication: device pairing --------------------------------------
  const opts = await ctx.newPage();
  await opts.goto(`${base}/options/options.html`);
  await opts.fill('#base-url', API);
  await opts.click('#connect-btn');
  try {
    await opts.waitForSelector('#pairing:not([hidden])', { timeout: 15000 });
  } catch {
    check('pairing started after the origin-permission request', false, await opts.textContent('#status'));
    throw new Error('stop');
  }
  const permAfter = await sw.evaluate((o) => chrome.permissions.contains({ origins: [`${o}/*`] }), API);
  check('host access granted for exactly the typed origin', permAfter === true);
  const other = await sw.evaluate(() => chrome.permissions.contains({ origins: ['https://example.com/*'] }));
  check('no access to other origins', other === false);
  const code = (await opts.textContent('#user-code')).trim();
  const info = await apiCall(`/api/v1/extension/pairing/${encodeURIComponent(code)}`, { token });
  check('platform shows the pending pairing to the signed-in user', info.status === 200 && info.data.browser === 'chrome', `status ${info.status}`);
  const decide = await apiCall(`/api/v1/extension/pairing/${encodeURIComponent(code)}/decision`, { method: 'POST', token, body: { approve: true, page_content: true } });
  check('user approves the pairing', decide.data?.status === 'approved');
  await opts.waitForFunction(() => document.querySelector('#status')?.textContent === 'Connected.', null, { timeout: 20000 });
  const st = await storage(['key', 'baseUrl', 'permissions']);
  check('extension redeemed a key and stored it in chrome.storage.local', typeof st.key === 'string' && st.key.length > 20 && st.baseUrl === API);
  check('options page never renders the key', !(await opts.content()).includes(st.key));

  // --- page-context permission boundary -------------------------------------
  const page = await ctx.newPage();
  await page.goto(`${API}/health`);
  const tabId = await sw.evaluate(async (url) => (await chrome.tabs.query({})).find((t) => t.url?.startsWith(url))?.id, `${API}/health`);
  const granted = await sw.evaluate(async (id) => (await chrome.scripting.executeScript({ target: { tabId: id }, func: () => location.host }))[0].result, tabId);
  check('script access to the granted platform origin works', granted === u.host);
  const p2 = await ctx.newPage();
  await p2.goto(`http://localhost:${u.port}/health`);
  const tab2 = await sw.evaluate(async (url) => (await chrome.tabs.query({})).find((t) => t.url?.startsWith(url))?.id, `http://localhost:${u.port}/health`);
  const denied = await sw.evaluate(async (id) => { try { await chrome.scripting.executeScript({ target: { tabId: id }, func: () => document.body.innerText }); return 'read'; } catch (e) { return String(e.message); } }, tab2);
  check('page content of a non-granted origin cannot be read without a user gesture', denied !== 'read', denied.slice(0, 90));
  await p2.close();

  // --- redaction preview -> background -> API ---------------------------------
  const secret = 'sk-live-ABCDEFGHIJKLMNOPQRSTUVWX1234';
  const pendingId = crypto.randomUUID();
  await sw.evaluate(({ id, secret: s, url }) => chrome.storage.session.set({ [`pending:${id}`]: {
    action: 'summarize', page: { url, title: 'Verify page' }, host: new URL(url).hostname, created: Date.now(), projects: [],
    content: { selection: '', pageContent: `Contact alice@example.com, card 4111 1111 1111 1111, key ${s}. The quarterly plan is ready.`, host: new URL(url).hostname },
  } }), { id: pendingId, secret, url: `${API}/health` });
  const confirm = await ctx.newPage();
  await confirm.goto(`${base}/confirm/confirm.html?id=${pendingId}`);
  const preview = await confirm.inputValue('#preview');
  check('preview shows the page text', preview.includes('quarterly plan'));
  // By design (redact.js mirrors app/extension/redaction.py) secrets and card
  // numbers are removed; ordinary e-mail addresses are not.
  check('preview has the card number and API key removed', !preview.includes('4111 1111') && !preview.includes(secret), preview.replace(/\s+/g, ' ').slice(0, 140));
  check('redaction count shown', /sensitive item/.test(await confirm.textContent('#redactions')));
  check('"remember this site" offered for page content', await confirm.isVisible('#remember-row'));
  const closed = confirm.waitForEvent('close', { timeout: 20000 }).then(() => true, () => false);
  await confirm.click('#approve');
  check('confirm → background → POST /extension/actions succeeded (window closed)', await closed);
  const convs = await apiCall('/api/v1/conversations?limit=20', { token });
  const conv = convs.data?.[0];
  check('a conversation was created for the user', Boolean(conv), `${convs.status}`);
  const msgs = conv ? (await apiCall(`/api/v1/conversations/${conv.id}/messages?limit=50`, { token })).data : [];
  const sent = JSON.stringify(msgs);
  check('server received redacted content only', sent.includes('quarterly plan') && !sent.includes(secret) && !sent.includes('4111 1111'));
  const last = await storage(['lastResult']);
  check('badge/result recorded success', last.lastResult?.kind === 'ok', last.lastResult?.message);

  // --- side panel --------------------------------------------------------------
  const panel = await ctx.newPage();
  await panel.goto(`${base}/sidepanel/sidepanel.html`);
  await panel.waitForSelector('#connected:not([hidden])', { timeout: 10000 });
  await panel.waitForSelector('#messages .msg', { timeout: 10000 });
  check('side panel lists the conversation and opens its thread', (await panel.locator('#messages .msg').count()) >= 1);
  check('side panel registered as the Chrome side panel', manifest.side_panel?.default_path === 'sidepanel/sidepanel.html');
  await panel.click('#tab-tasks');
  await panel.waitForSelector('#view-tasks li', { timeout: 10000 });
  check('tasks tab loads from the API', (await panel.locator('#view-tasks li').count()) >= 1);

  // --- error handling: unreachable platform ------------------------------------
  await sw.evaluate(() => chrome.storage.local.set({ baseUrl: 'http://127.0.0.1:9' }));
  await panel.reload();
  await panel.waitForFunction(() => /could not be reached|did not respond/.test(document.querySelector('#banner')?.textContent ?? ''), null, { timeout: 30000 });
  check('unreachable platform → clear error banner, key kept', Boolean((await storage(['key'])).key));
  await sw.evaluate((a) => chrome.storage.local.set({ baseUrl: a, lastResult: null }), API);

  // --- sign-out: Disconnect revokes on the server and forgets locally ------------
  const connId = (await storage(['connectionId'])).connectionId;
  await opts.reload();
  await opts.click('#disconnect');
  await opts.waitForFunction(() => /Disconnected and revoked/.test(document.querySelector('#status')?.textContent ?? ''), null, { timeout: 10000 });
  const after = await storage(['key', 'connectionId']);
  check('sign-out clears the key locally', !after.key && !after.connectionId);
  const conns = (await apiCall('/api/v1/extension/connections', { token })).data ?? [];
  const row = conns.find((c) => c.id === connId);
  check('sign-out revoked the connection on the server', !row || Boolean(row.revoked_at) || row.status === 'revoked', JSON.stringify(row ?? 'gone').slice(0, 120));
  const reuse = await apiCall('/api/v1/extension/status', { token: st.key });
  check('the old key is rejected after sign-out', reuse.status === 401, `status ${reuse.status}`);

  // --- error handling: key revoked in the platform -> 401 handling ---------------
  await sw.evaluate(({ a, k }) => chrome.storage.local.set({ baseUrl: a, key: k }), { a: API, k: st.key });
  await panel.reload();
  await panel.waitForSelector('#disconnected:not([hidden])', { timeout: 15000 });
  await panel.waitForTimeout(1500);
  check('revoked key → 401 → extension forgets the key', !(await storage(['key'])).key);
  const msg = await panel.textContent('#banner');
  check('revoked key → side panel keeps telling the user to reconnect', /revoked or expired/.test(msg), JSON.stringify(msg));
} catch (e) {
  if (e.message !== 'stop') { check('harness completed', false, e.message); }
} finally {
  await ctx.close();
  rmSync(profile, { recursive: true, force: true });
  rmSync(EXT, { recursive: true, force: true });
}
const failed = results.filter((r) => !r.ok).length;
console.log(`\n${results.length - failed}/${results.length} checks passed`);
process.exit(failed ? 1 : 0);

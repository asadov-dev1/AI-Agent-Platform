// Drives the real background.js against a faked browser API and a stubbed
// network, covering consent, redaction, blocks, revocation and message auth.
import assert from 'node:assert/strict';
import { test } from 'node:test';

const BASE = 'https://platform.example.com';
const KEY = 'aap_0123abcd_SECRETSECRETSECRETSECRETSECRET1';
const mem = () => {
  const data = {};
  return {
    data,
    async get(keys) {
      if (keys === null) return { ...data };
      const list = Array.isArray(keys) ? keys : [keys];
      return Object.fromEntries(list.filter((k) => k in data).map((k) => [k, data[k]]));
    },
    async set(obj) { Object.assign(data, obj); },
    async remove(keys) { for (const k of [].concat(keys)) delete data[k]; },
  };
};
const local = mem(), session = mem();
const calls = { fetch: [], windows: [], opened: 0, scripting: [], badge: [] };
let onClicked, onMessage, pageResult;
globalThis.setTimeout = (fn) => 0;
globalThis.chrome = {
  runtime: { id: 'ext-id', onInstalled: { addListener() {} }, onStartup: { addListener() {} }, onMessage: { addListener: (fn) => { onMessage = fn; } },
    getURL: (p) => `chrome-extension://ext-id/${p}`, openOptionsPage: () => { calls.opened += 1; } },
  contextMenus: { removeAll: (cb) => cb?.(), create() {}, onClicked: { addListener: (fn) => { onClicked = fn; } } },
  storage: { local, session, onChanged: { addListener() {} } },
  action: { setBadgeText: (b) => calls.badge.push(b.text), setBadgeBackgroundColor() {} },
  sidePanel: { setPanelBehavior() {}, open: async () => {} },
  windows: { create: (o) => calls.windows.push(o) },
  scripting: { executeScript: async (o) => { calls.scripting.push(o); return [{ result: pageResult }]; } },
};
let respond = () => new Response('{}', { status: 200 });
globalThis.fetch = async (url, init) => { calls.fetch.push({ url, init, body: init.body ? JSON.parse(init.body) : null }); return respond(url, init); };
await import('../src/background.js');

const STATUS = { connected: true, connection_id: 1, browser: 'chrome', permissions: { actions: ['summarize', 'explain', 'research', 'save_memory', 'send_project'], page_content: false }, domain_rules: {}, projects: [{ id: 7, name: 'Proj' }], key_expires_at: null };
function reset({ connected = true, status = STATUS, permissions = status.permissions, domainConsent = {} } = {}) {
  for (const k of Object.keys(local.data)) delete local.data[k];
  for (const k of Object.keys(session.data)) delete session.data[k];
  if (connected) Object.assign(local.data, { baseUrl: BASE, key: KEY, permissions, serverRules: status.domain_rules, projects: status.projects, domainConsent });
  calls.fetch.length = 0; calls.windows.length = 0; calls.scripting.length = 0; calls.opened = 0;
  pageResult = { url: 'https://news.example.com/story?session=SECRET#top', title: 'Story', selected_text: '', page_content: 'Body of the page.', truncated: false };
  respond = (url) => (url.endsWith('/status') ? new Response(JSON.stringify(status)) : new Response(JSON.stringify({ action: 'summarize', conversation_id: 9, message_id: 3, redactions: {}, truncated: false }), { status: 202 }));
}
const click = (id, info = {}) => onClicked({ menuItemId: id, pageUrl: 'https://news.example.com/story?session=SECRET#top', ...info }, { id: 5, url: 'https://news.example.com/story' });
const flush = () => new Promise((r) => setImmediate(r));
const actionCall = () => calls.fetch.find((c) => c.url.endsWith('/actions'));

test('selection action: sends redacted text with consent, Bearer key only to the platform, cleaned URL', async () => {
  reset();
  await click('summarize', { selectionText: 'The sky is blue. key sk-abcdefghijklmnopqrstuvwx' });
  await flush();
  const call = actionCall();
  assert.equal(call.url, `${BASE}/api/v1/extension/actions`);
  assert.equal(call.init.headers.Authorization, `Bearer ${KEY}`);
  assert.deepEqual(call.body.consent, { selection: true, page_content: false });
  assert.equal(call.body.url, 'https://news.example.com/story');
  assert.ok(call.body.context.selected_text.includes('The sky is blue.') && !call.body.context.selected_text.includes('sk-abcdef'));
  assert.equal(call.body.context.page_content, undefined, 'page content is never sent when only a selection was chosen');
  for (const c of calls.fetch) assert.ok(c.url.startsWith(BASE), 'the key is only ever sent to the platform origin');
  assert.equal(local.data.lastConversationId, 9);
  assert.equal(local.data.lastResult.kind, 'ok');
  assert.equal(calls.windows.length, 0);
});

test('page content without permission is refused and nothing is sent', async () => {
  reset();
  await click('summarize');
  await flush();
  assert.equal(actionCall(), undefined);
  assert.equal(local.data.lastResult.kind, 'error');
  assert.match(local.data.lastResult.message, /not permitted/i);
});

test('page content when permitted opens a preview; nothing is sent until approved; "always" is remembered', async () => {
  reset({ status: { ...STATUS, permissions: { actions: ['summarize'], page_content: true } } });
  await click('summarize');
  await flush();
  assert.equal(actionCall(), undefined, 'no silent send');
  assert.equal(calls.windows.length, 1);
  const id = new URL(calls.windows[0].url).searchParams.get('id');
  assert.ok(session.data[`pending:${id}`]);
  const sender = { id: 'ext-id', url: 'chrome-extension://ext-id/confirm/confirm.html' };
  let reply;
  const keep = onMessage({ type: 'confirm', id, instruction: 'tl;dr', remember: true }, sender, (r) => { reply = r; });
  assert.equal(keep, true);
  await flush(); await flush();
  assert.deepEqual(reply, { ok: true });
  const call = actionCall();
  assert.deepEqual(call.body.consent, { selection: false, page_content: true });
  assert.equal(call.body.context.page_content, 'Body of the page.');
  assert.equal(call.body.instruction, 'tl;dr');
  assert.equal(local.data.domainConsent['news.example.com'], 'always');
  assert.equal(session.data[`pending:${id}`], undefined, 'pending capture is deleted after use');
  // next time on that domain: no dialog
  calls.fetch.length = 0; calls.windows.length = 0;
  await click('summarize');
  await flush();
  assert.equal(calls.windows.length, 0);
  assert.equal(actionCall().body.consent.page_content, true);
});

test('domains blocked on the platform are refused before anything is captured or sent', async () => {
  reset({ status: { ...STATUS, domain_rules: { 'example.com': 'block' } } });
  await click('summarize', { selectionText: 'text' });
  await flush();
  assert.equal(actionCall(), undefined);
  assert.equal(calls.scripting.length, 0, 'the page is not even read');
  assert.match(local.data.lastResult.message, /blocked/i);
});

test('non-web pages and disallowed actions are refused', async () => {
  reset();
  await onClicked({ menuItemId: 'summarize', pageUrl: 'chrome://settings', selectionText: 'x' }, { id: 5, url: 'chrome://settings' });
  await flush();
  assert.equal(actionCall(), undefined);
  reset({ status: { ...STATUS, permissions: { actions: ['summarize'], page_content: false } } });
  await click('research', { selectionText: 'x' });
  await flush();
  assert.equal(actionCall(), undefined);
  assert.match(local.data.lastResult.message, /turned off/i);
});

test('not connected: opens options, sends nothing', async () => {
  reset({ connected: false });
  await click('summarize', { selectionText: 'x' });
  await flush();
  assert.equal(calls.fetch.length, 0);
  assert.equal(calls.opened, 1);
});

test('a revoked key (401) clears the stored credential', async () => {
  reset();
  respond = (url) => (url.endsWith('/status') ? new Response(JSON.stringify(STATUS)) : new Response(JSON.stringify({ message: 'revoked' }), { status: 401 }));
  await click('summarize', { selectionText: 'x' });
  await flush();
  assert.equal(local.data.key, null);
  assert.match(local.data.lastResult.message, /revoked or expired/i);
});

test('runtime messages from anything but the extension itself are ignored', async () => {
  reset();
  assert.equal(onMessage({ type: 'confirm', id: 'x' }, { id: 'other', url: 'chrome-extension://other/p.html' }, () => {}), false);
  assert.equal(onMessage({ type: 'confirm', id: 'x' }, { id: 'ext-id', url: 'https://evil.example/page' }, () => {}), false);
  assert.equal(onMessage({ type: 'confirm', id: 'x' }, { id: 'ext-id' }, () => {}), false);
});

test('the result the background reports is visible to load() (side panel banner)', async () => {
  // Regression: load() read only DEFAULTS keys and lastResult was missing, so
  // the side panel never showed background errors or the revocation notice.
  const { load } = await import('../src/lib/storage.js');
  reset({ connected: false });
  await click('summarize', { selectionText: 'hello' });
  await flush();
  const state = await load();
  assert.equal(state.lastResult?.kind, 'error');
  assert.match(state.lastResult.message, /Not connected/);
});

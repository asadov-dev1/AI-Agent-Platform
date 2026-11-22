import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createRequire } from 'node:module';
import { redact, totalRedactions } from '../src/lib/redact.js';
import { cleanUrl, hostOf, matchingRule } from '../src/lib/domains.js';
import { PlatformError, normalizeBaseUrl, originPermissionPattern, request } from '../src/lib/platform-api.js';
import { pageContentPolicy } from '../src/lib/storage.js';
import { capturePage } from '../src/lib/capture.js';

test('redaction removes the same secrets the server removes', () => {
  const text = 'token sk-abcdefghijklmnopqrstuvwx and password: hunter2hunter2 card 4111 1111 1111 1111 not-a-card 1234 5678 9012 3456 '
    + 'aws AKIAABCDEFGHIJKLMNOP ssn 123-45-6789 Bearer abcdefghijklmnop1234 normal prose.';
  const r = redact(text);
  for (const secret of ['sk-abcdefghijklmnopqrstuvwx', 'hunter2hunter2', '4111 1111 1111 1111', 'AKIAABCDEFGHIJKLMNOP', '123-45-6789', 'abcdefghijklmnop1234']) {
    assert.ok(!r.text.includes(secret), secret);
  }
  assert.ok(r.text.includes('1234 5678 9012 3456') && r.text.includes('normal prose.'));
  for (const k of ['api_key', 'credential_assignment', 'payment_card', 'us_ssn', 'bearer_token']) assert.ok(r.counts[k] >= 1, k);
  const pem = '-----BEGIN RSA PRIVATE KEY-----\nMIIEabc\n-----END RSA PRIVATE KEY-----';
  const jwt = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop';
  const plat = `aap_0123abcd_${'A'.repeat(30)}`;
  const out = redact(`${pem} ${jwt} ${plat}`);
  assert.equal(totalRedactions(out.counts), 3);
  assert.ok(!out.text.includes('MIIEabc') && !out.text.includes(plat));
});

test('only http(s) pages are accepted and rules cover subdomains', () => {
  assert.equal(hostOf('https://Docs.Example.com:8443/a?b=1'), 'docs.example.com');
  for (const bad of ['file:///etc/passwd', 'chrome://settings', 'javascript:alert(1)', 'about:blank', 'moz-extension://x/y', 'nonsense']) assert.equal(hostOf(bad), null, bad);
  const rules = { 'example.com': 'block', 'docs.example.com': 'allow' };
  assert.equal(matchingRule('www.example.com', rules), 'block');
  assert.equal(matchingRule('a.docs.example.com', rules), 'allow');
  assert.equal(matchingRule('notexample.com', rules), null);
  assert.equal(cleanUrl('https://u:p@example.com:8443/p/a?token=abc#frag'), 'https://example.com:8443/p/a');
});

test('platform URL must be https (loopback http allowed) and carry no credentials', () => {
  assert.equal(normalizeBaseUrl('https://platform.example.com/some/path'), 'https://platform.example.com');
  assert.equal(normalizeBaseUrl('http://localhost:3000'), 'http://localhost:3000');
  for (const bad of ['http://platform.example.com', 'https://u:p@platform.example.com', 'ftp://x.com', 'not a url', 'javascript:alert(1)']) {
    assert.throws(() => normalizeBaseUrl(bad), PlatformError, bad);
  }
});

test('requests send the key only as a Bearer header, never cookies, and surface server errors', async () => {
  let seen;
  const ok = async (url, init) => { seen = { url, init }; return new Response(JSON.stringify({ a: 1 }), { status: 200 }); };
  assert.deepEqual(await request('https://p.example.com', '/api/v1/extension/status', { key: 'aap_k', fetchImpl: ok }), { a: 1 });
  assert.equal(seen.url, 'https://p.example.com/api/v1/extension/status');
  assert.equal(seen.init.headers.Authorization, 'Bearer aap_k');
  assert.equal(seen.init.credentials, 'omit');
  assert.equal(seen.init.redirect, 'error');
  assert.ok(!seen.url.includes('aap_k'));
  const denied = async () => new Response(JSON.stringify({ error: 'authorization_error', message: 'nope' }), { status: 403 });
  await assert.rejects(request('https://p.example.com', '/x', { key: 'k', fetchImpl: denied }), (e) => e.status === 403 && e.message === 'nope');
  const down = async () => { throw new TypeError('fetch failed'); };
  await assert.rejects(request('https://p.example.com', '/x', { fetchImpl: down }), (e) => e.code === 'network');
});

test('page-content policy: block > not permitted > allowed rule/always > ask', () => {
  const base = { permissions: { page_content: true }, serverRules: {}, domainConsent: {} };
  assert.equal(pageContentPolicy(base, 'a.com', matchingRule), 'ask');
  assert.equal(pageContentPolicy({ ...base, domainConsent: { 'a.com': 'always' } }, 'a.com', matchingRule), 'allowed');
  assert.equal(pageContentPolicy({ ...base, serverRules: { 'a.com': 'allow' } }, 'a.com', matchingRule), 'allowed');
  assert.equal(pageContentPolicy({ ...base, serverRules: { 'a.com': 'block' }, domainConsent: { 'a.com': 'always' } }, 'a.com', matchingRule), 'blocked');
  assert.equal(pageContentPolicy({ ...base, permissions: { page_content: false } }, 'a.com', matchingRule), 'not_permitted');
});

let JSDOM;
try { ({ JSDOM } = createRequire(new URL('../../frontend/package.json', import.meta.url))('jsdom')); } catch { /* jsdom not installed */ }

test('capture skips scripts, forms, password/card fields, editable and hidden content', { skip: !JSDOM && 'jsdom not available' }, () => {
  const dom = new JSDOM(`<html><head><title>Story</title></head><body><nav>menu</nav><main>
    <h1>Headline</h1><p>Visible paragraph.</p><script>var secret='SCRIPTSECRET'</script>
    <form><input value="FORMVALUE"><input type="password" value="PW"><textarea>TEXTAREA</textarea></form>
    <div contenteditable="true">DRAFT TEXT</div><div hidden>HIDDEN</div><div aria-hidden="true">ARIA</div>
    <div style="display:none">DISPLAYNONE</div><div autocomplete="cc-number">4111</div><p>Second.</p></main></body></html>`, { url: 'https://example.com/story?x=1' });
  const out = capturePage(60000, dom.window.document, dom.window);
  assert.equal(out.title, 'Story');
  assert.ok(out.page_content.includes('Headline') && out.page_content.includes('Visible paragraph.') && out.page_content.includes('Second.'));
  for (const leak of ['SCRIPTSECRET', 'FORMVALUE', 'PW', 'TEXTAREA', 'DRAFT', 'HIDDEN', 'ARIA', 'DISPLAYNONE', '4111', 'menu']) assert.ok(!out.page_content.includes(leak), leak);
  const big = new JSDOM(`<body><main><p>${'word '.repeat(5000)}</p></main></body>`);
  const trimmed = capturePage(1000, big.window.document, big.window);
  assert.ok(trimmed.truncated && trimmed.page_content.length <= 1000);
});

test('host-permission pattern: exact origin on Chrome, port-less on Firefox (bug 1362809)', () => {
  assert.equal(originPermissionPattern('http://127.0.0.1:8110', 'chrome'), 'http://127.0.0.1:8110/*');
  assert.equal(originPermissionPattern('http://127.0.0.1:8110', 'firefox'), 'http://127.0.0.1/*');
  assert.equal(originPermissionPattern('https://platform.example.com/path', 'firefox'), 'https://platform.example.com/*');
  assert.equal(originPermissionPattern('https://platform.example.com:8443', 'chrome'), 'https://platform.example.com:8443/*');
  assert.equal(originPermissionPattern('http://[::1]:8000', 'firefox'), 'http://[::1]/*');
  // Never broadens scheme or host, and still refuses insecure non-loopback origins.
  assert.throws(() => originPermissionPattern('http://platform.example.com', 'firefox'), PlatformError);
  assert.throws(() => originPermissionPattern('not a url', 'chrome'), PlatformError);
});

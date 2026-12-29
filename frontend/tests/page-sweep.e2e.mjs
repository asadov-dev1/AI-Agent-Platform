// Console + network sweep of every static page, signed in, against an ISOLATED stack.
//   SWEEP_WEB=http://localhost:3100 SWEEP_API=http://127.0.0.1:8110 node tests/page-sweep.e2e.mjs
// For each page at desktop and mobile widths: console errors, uncaught page errors,
// failed requests, HTTP >= 500, unexpected 4xx, horizontal overflow, and whether an
// error boundary rendered. Exit 0 only if no page has a finding.
import { chromium } from '@playwright/test';

const WEB = process.env.SWEEP_WEB, API = process.env.SWEEP_API;
for (const u of [WEB, API]) {
  if (!u || !/^http:\/\/(localhost|127\.0\.0\.1):(?!8001\b)\d+$/.test(u)) { console.error('isolated loopback URLs required'); process.exit(2); }
}
const PAGES = (process.env.SWEEP_SELFTEST ? ['/__sweep_selftest'] : []).concat(['/', '/chat', '/agents', '/files', '/workspaces', '/workflows', '/approvals', '/goals', '/memory', '/research',
  '/code', '/browser', '/marketplace', '/integrations', '/developer', '/devices', '/extension', '/notifications', '/organizations',
  '/proactive', '/evaluations', '/billing', '/settings', '/control-center', '/operations', '/metrics', '/admin']);
// 4xx that are the correct answer for an ordinary user (admin-only data), not defects.
const EXPECTED_4XX = [/\/api\/v1\/admin\//, /\/api\/v1\/metrics/];

const user = `sweep_${Date.now().toString(36)}`, pw = 'correct-horse-battery-staple';
const reg = await fetch(`${API}/api/v1/auth/register`, { method: 'POST', headers: { 'content-type': 'application/json' },
  body: JSON.stringify({ username: user, password: pw }) });
if (reg.status !== 201) { console.error('register failed', reg.status); process.exit(1); }

const browser = await chromium.launch();
let total = 0;
for (const vp of [{ name: 'desktop', width: 1366, height: 900 }, { name: 'mobile', width: 390, height: 844 }]) {
  const ctx = await browser.newContext({ viewport: { width: vp.width, height: vp.height } });
  const page = await ctx.newPage();
  await page.goto(`${WEB}/login`, { waitUntil: 'networkidle' });
  await page.fill('#username', user);
  await page.fill('#password', pw);
  await page.click('button[type="submit"]');
  await page.waitForURL(u => !u.pathname.startsWith('/login'), { timeout: 30000 });
  for (const p of PAGES) {
    const f = [];
    const onConsole = m => { if (m.type() === 'error') f.push(`console: ${m.text().slice(0, 160)}`); };
    const onPageError = e => f.push(`pageerror: ${String(e).slice(0, 160)}`);
    const onFailed = r => { const why = r.failure()?.errorText || ''; if (!/ERR_ABORTED/.test(why)) f.push(`requestfailed: ${r.url().replace(API, 'API')} ${why}`); };
    const onResponse = r => {
      const s = r.status(), url = r.url();
      if (s >= 500) f.push(`HTTP ${s} ${url.replace(API, 'API')}`);
      else if (s >= 400 && url.startsWith(API) && !EXPECTED_4XX.some(rx => rx.test(url))) f.push(`HTTP ${s} ${url.replace(API, 'API')}`);
    };
    page.on('console', onConsole); page.on('pageerror', onPageError); page.on('requestfailed', onFailed); page.on('response', onResponse);
    if (p === '/__sweep_selftest') await page.addInitScript(() => { if (location.pathname === '/__sweep_selftest') console.error('sweep self-test'); });
    await page.goto(`${WEB}${p}`, { waitUntil: 'networkidle', timeout: 45000 }).catch(e => f.push(`navigation: ${String(e).slice(0, 120)}`));
    await page.waitForTimeout(500);
    const landed = new URL(page.url()).pathname;
    if (landed.startsWith('/login')) f.push('redirected to /login (not signed in)');
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    if (overflow > 2) f.push(`horizontal overflow ${overflow}px`);
    const boundary = await page.locator('text=/something went wrong|application error/i').count();
    if (boundary) f.push('error boundary rendered');
    page.off('console', onConsole); page.off('pageerror', onPageError); page.off('requestfailed', onFailed); page.off('response', onResponse);
    // A 401/403 is expected when the server answers correctly for a non-admin; report but do not count admin pages.
    total += f.length;
    console.log(`  ${f.length ? 'FIND' : 'OK  '}  ${vp.name.padEnd(7)} ${p}${f.length ? '\n          ' + [...new Set(f)].join('\n          ') : ''}`);
  }
  await ctx.close();
}
await browser.close();
console.log(`page sweep: ${total} finding(s)`);
process.exit(total ? 1 : 0);

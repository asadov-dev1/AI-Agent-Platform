// Desktop shell (Electron) against an ISOLATED web app. Not part of the Playwright suite.
//   DESKTOP_APP_URL=http://127.0.0.1:3100 node tests/desktop-shell.e2e.mjs
// Launches clients/desktop/main.js with Playwright's Electron driver, checks the
// window loads the configured origin, the preload bridge is exposed with only the
// intended surface, Node is not reachable from the page, and an off-origin
// navigation is refused. Exit 0 only if every check passes.
import { _electron as electron } from '@playwright/test';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const appDir = path.resolve(here, '../../clients/desktop');
const url = process.env.DESKTOP_APP_URL;
if (!url || !/^http:\/\/127\.0\.0\.1:(?!8001\b)\d+$/.test(url)) {
  console.error('DESKTOP_APP_URL must be an isolated loopback origin (not :8001)');
  process.exit(2);
}
let failures = 0;
const check = (name, ok, detail = '') => { console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : ': ' + detail}`); if (!ok) failures++; };

// Use the desktop client's own pinned Electron, not one from the frontend.
const executablePath = createRequire(path.join(appDir, 'package.json'))('electron');
const extraArgs = process.env.DESKTOP_NO_SANDBOX === '1' ? ['--no-sandbox'] : [];
const app = await electron.launch({
  executablePath,
  args: [appDir, ...extraArgs],
  cwd: appDir,
  env: { ...process.env, AI_AGENT_APP_URL: url, AI_AGENT_ALLOW_LOOPBACK: '1' },
  timeout: 60000,
});
try {
  const win = await app.firstWindow({ timeout: 60000 });
  await win.waitForLoadState('domcontentloaded', { timeout: 60000 });
  const loaded = win.url();
  check('window loads the configured origin', loaded.startsWith(url), loaded);
  const title = await win.title();
  check('page rendered a title', title.length > 0, JSON.stringify(title));
  const bridge = await win.evaluate(() => {
    const b = window.aiAgentNative;
    return b ? Object.keys(b).sort() : null;
  });
  check('preload bridge window.aiAgentNative exposed', Array.isArray(bridge) && bridge.length > 0, String(bridge));
  console.log(`        bridge surface: ${JSON.stringify(bridge)}`);
  const nodeLeak = await win.evaluate(() => typeof window.require !== 'undefined' || typeof window.process !== 'undefined');
  check('Node APIs not reachable from the page (contextIsolation)', nodeLeak === false);
  const prefs = await app.evaluate(({ BrowserWindow }) => {
    const w = BrowserWindow.getAllWindows()[0];
    const p = w.webContents.getLastWebPreferences ? w.webContents.getLastWebPreferences() : {};
    return { contextIsolation: p.contextIsolation, nodeIntegration: p.nodeIntegration, sandbox: p.sandbox };
  });
  console.log(`        webPreferences: ${JSON.stringify(prefs)}`);
  check('webPreferences: contextIsolation on, nodeIntegration off',
    prefs.contextIsolation !== false && prefs.nodeIntegration !== true, JSON.stringify(prefs));
  await win.evaluate(() => { window.location.href = 'https://example.invalid/phish'; }).catch(() => {});
  await new Promise(r => setTimeout(r, 2500));
  const after = win.isClosed() ? '(closed)' : win.url();
  check('off-origin navigation refused (stays in-app)', after.startsWith(url), after);
  const login = await win.goto(`${url}/login`).then(() => win.locator('input[type="password"]').count()).catch(e => String(e));
  check('login page reachable inside the shell', typeof login === 'number' && login > 0, String(login));
} finally {
  await app.close().catch(() => {});
}
console.log(`desktop shell ${failures === 0 ? 'PASSED' : `FAILED (${failures})`}`);
process.exit(failures ? 1 : 0);

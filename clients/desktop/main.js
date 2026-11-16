// Desktop shell: loads the SAME web app (no duplicated business logic) in a
// locked-down window. APP_URL is the deployed web origin.
const { app, BrowserWindow, Notification, dialog, ipcMain, safeStorage, session, shell } = require('electron');
const fs = require('node:fs');
const path = require('node:path');
const { resolveAppUrl } = require('./app-url');

// Packaged builds use the origin baked in at build time (scripts/write-config.js);
// development runs take AI_AGENT_APP_URL (http is accepted for loopback only).
function loadAppUrl() {
  if (app.isPackaged) {
    const cfg = JSON.parse(fs.readFileSync(path.join(__dirname, 'build', 'app-config.json'), 'utf8'));
    return resolveAppUrl(cfg.appUrl);
  }
  return resolveAppUrl(process.env.AI_AGENT_APP_URL, { allowInsecureLoopback: true });
}
let APP_URL;
try { APP_URL = loadAppUrl(); } catch (err) {
  dialog.showErrorBox('AI Agent Platform is not configured', String(err.message || err));
  app.exit(2);
}
const ORIGIN = APP_URL ? new URL(APP_URL).origin : '';
const store = () => path.join(app.getPath('userData'), 'secure-store.json');
let win = null;
let pendingLink = null;

function readStore() {
  try { return JSON.parse(fs.readFileSync(store(), 'utf8')); } catch { return {}; }
}
function writeStore(data) {
  fs.writeFileSync(store(), JSON.stringify(data), { mode: 0o600 });
}

function toPath(link) {
  try {
    const u = new URL(link);
    if (u.protocol !== 'aiagent:') return null;
    const p = `/${u.host}${u.pathname}`.replace(/\/+/g, '/') + u.search + u.hash;
    return p.startsWith('//') ? null : p;
  } catch { return null; }
}
function openLink(link) {
  const p = toPath(link);
  if (!p) return;
  if (win) { if (win.isMinimized()) win.restore(); win.focus(); win.webContents.send('deep-link', p); }
  else pendingLink = p;
}

if (APP_URL && !app.requestSingleInstanceLock()) app.quit();
if (APP_URL) app.setAsDefaultProtocolClient('aiagent');
app.on('second-instance', (_e, argv) => { const l = argv.find((a) => a.startsWith('aiagent://')); if (l) openLink(l); else win?.focus(); });
app.on('open-url', (e, url) => { e.preventDefault(); openLink(url); }); // macOS

ipcMain.handle('secure:get', (_e, key) => {
  const raw = readStore()[key];
  if (!raw || !safeStorage.isEncryptionAvailable()) return null;
  try { return safeStorage.decryptString(Buffer.from(raw, 'base64')); } catch { return null; }
});
ipcMain.handle('secure:set', (_e, key, value) => {
  if (!safeStorage.isEncryptionAvailable()) return; // never fall back to plaintext
  const data = readStore();
  data[key] = safeStorage.encryptString(String(value)).toString('base64');
  writeStore(data);
});
ipcMain.handle('secure:remove', (_e, key) => { const d = readStore(); delete d[key]; writeStore(d); });
ipcMain.on('notify', (_e, title, body, url) => {
  if (!Notification.isSupported()) return;
  const n = new Notification({ title: String(title).slice(0, 120), body: String(body).slice(0, 200) });
  n.on('click', () => openLink(`aiagent:/${String(url).startsWith('/') ? '' : '/'}${url}`));
  n.show();
});

function createWindow() {
  // Only notifications are ever granted to the remote app.
  session.defaultSession.setPermissionRequestHandler((_wc, permission, cb) => cb(permission === 'notifications'));
  win = new BrowserWindow({
    width: 1280, height: 860, minWidth: 380, minHeight: 600, backgroundColor: '#050303',
    webPreferences: { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, sandbox: true, nodeIntegration: false },
  });
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('https://')) void shell.openExternal(url);
    return { action: 'deny' };
  });
  win.webContents.on('will-navigate', (e, url) => { if (new URL(url).origin !== ORIGIN) { e.preventDefault(); if (url.startsWith('https://')) void shell.openExternal(url); } });
  // Unreachable server: show a local page and retry (-3 = our own navigation abort).
  let retry = null;
  win.webContents.on('did-fail-load', (_e, code, _desc, _url, isMainFrame) => {
    if (!isMainFrame || code === -3 || !win) return;
    void win.loadFile(path.join(__dirname, 'offline.html'));
    clearTimeout(retry);
    retry = setTimeout(() => { if (win) void win.loadURL(APP_URL); }, 15000);
  });
  win.loadURL(APP_URL);
  win.webContents.once('did-finish-load', () => { if (pendingLink) { win.webContents.send('deep-link', pendingLink); pendingLink = null; } });
  win.on('closed', () => { win = null; });
}

if (APP_URL) app.whenReady().then(createWindow);
app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit(); });
app.on('activate', () => { if (!win) createWindow(); });

// Release-configuration guard: the only Linux artifact is the .deb, and the
// Chromium sandbox stays on. AppImage is unsupported/deferred for this release
// (docs/APPIMAGE_DEFERRED.md): it aborts when unprivileged user namespaces are
// restricted, and the only workaround (--no-sandbox) must never ship.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const root = path.join(__dirname, '..');
const pkg = JSON.parse(fs.readFileSync(path.join(root, 'package.json'), 'utf8'));
const main = fs.readFileSync(path.join(root, 'main.js'), 'utf8');

test('linux release target is the .deb only (AppImage deferred)', () => {
  assert.deepStrictEqual(pkg.build.linux.target, ['deb']);
  assert.ok(!JSON.stringify(pkg.build).includes('AppImage'));
  assert.strictEqual(pkg.build.appImage, undefined);
});

test('no packaging or release script disables the Chromium sandbox', () => {
  for (const [name, cmd] of Object.entries(pkg.scripts)) {
    if (name === 'start:dev-nosandbox') continue; // development-only, never packaged
    assert.ok(!cmd.includes('no-sandbox'), `${name}: ${cmd}`);
  }
  assert.ok(!main.includes('no-sandbox'));
  assert.ok(!/appendSwitch\(\s*['"]no-sandbox/.test(main));
});

test('renderer security settings are unchanged', () => {
  assert.match(main, /contextIsolation: true, sandbox: true, nodeIntegration: false/);
});

test('deb postinst always makes chrome-sandbox setuid root', () => {
  assert.strictEqual(pkg.build.deb.afterInstall, 'packaging/after-install.tpl');
  const tpl = fs.readFileSync(path.join(root, pkg.build.deb.afterInstall), 'utf8');
  assert.match(tpl, /^chmod 4755 '\/opt\/\$\{sanitizedProductName\}\/chrome-sandbox'$/m);
  assert.ok(!/chmod 0755[^\n]*chrome-sandbox/.test(tpl));
  assert.ok(!tpl.includes('no-sandbox\n') || tpl.includes('--no-sandbox is never used'));
});

// ---------------------------------------------------------------------------
// Product identity. electron-builder derives the Linux install directory
// (/opt/<sanitizedProductName>) from productName and has no separate option for
// it, and Chromium runs <install dir>/chrome-sandbox through
// CommandLine::PrependWrapper, which splits on whitespace: with a space in the
// directory every launch that uses the setuid sandbox aborts with "failed to
// execvp: /opt/AI". Windows and macOS have no such restriction, so only the
// Linux build overrides productName (npm script `dist:linux`); the display name
// stays "AI Agent Platform" everywhere a user sees it. The packaging checks
// below validate configuration only; they do not prove a Windows/macOS build.
// ---------------------------------------------------------------------------
const { getConfig, validateConfiguration } = require('app-builder-lib/out/util/config/config');
const { sanitizeFileName } = require('app-builder-lib/out/util/filename');
const { DebugLogger, log } = require('builder-util');

// electron-builder logs to process.stdout ("• loaded configuration ..."). node:test children
// speak to the runner over that same stdout, so stray writes intermittently corrupt its framing
// ("Unable to deserialize cloned data"; seen in 1 of 6 runs). Send the logger to a null sink.
log.stream = { write() { return true; } };

const DISPLAY = 'AI Agent Platform';
const LINUX_INSTALL_NAME = 'AI-Agent-Platform';

function cliOverrides(script) {
  const out = {};
  for (const m of script.matchAll(/(?:^|\s)-c\.(\w+)=(\S+)/g)) out[m[1]] = m[2];
  return out;
}
async function effective(scriptName) {
  const overrides = cliOverrides(pkg.scripts[scriptName] || '');
  const cfg = await getConfig(root, null, overrides, { metadata: pkg, devMetadata: null });
  await validateConfiguration(cfg, new DebugLogger()); // throws on unknown/invalid options
  return cfg;
}

test('the base productName is the display name; only the Linux script overrides it', async () => {
  assert.strictEqual(pkg.build.productName, DISPLAY);
  assert.deepStrictEqual(cliOverrides(pkg.scripts['dist:linux']), { productName: LINUX_INSTALL_NAME });
  assert.deepStrictEqual(cliOverrides(pkg.scripts['dist:win']), {});
  assert.deepStrictEqual(cliOverrides(pkg.scripts['dist:mac']), {});
  assert.strictEqual(pkg.scripts.dist, undefined, 'a platform-less `dist` would build Linux with a spaced install dir');
});

test('linux: install directory has no whitespace, display name and WM class are explicit', async () => {
  const cfg = await effective('dist:linux');
  assert.doesNotMatch(sanitizeFileName(cfg.productName), /\s/);
  assert.strictEqual(sanitizeFileName(cfg.productName), LINUX_INSTALL_NAME);
  assert.strictEqual(cfg.linux.desktop.Name, DISPLAY);
  // Chromium sets WM_CLASS from the executable name (measured in a container):
  // the desktop entry must match it or the launcher cannot group the window.
  assert.strictEqual(cfg.linux.desktop.StartupWMClass, pkg.name);
  assert.deepStrictEqual(cfg.linux.target, ['deb']);
});

for (const platform of ['win', 'mac']) {
  test(`${platform}: user-facing name keeps the spaces; artifact file names have none`, async () => {
    const cfg = await effective(`dist:${platform}`);
    assert.strictEqual(cfg.productName, DISPLAY);
    assert.strictEqual(sanitizeFileName(cfg.productName), DISPLAY);
    const art = cfg[platform].artifactName;
    assert.strictEqual(art, 'ai-agent-platform-desktop-${version}-${arch}.${ext}');
    assert.doesNotMatch(art, /\s/);
  });
}

test('appId and runtime app name (user-data directory) do not depend on productName', () => {
  // Electron derives app.getName()/userData from package.json "name" (there is no
  // top-level productName), so renaming the product never moves user data.
  assert.strictEqual(pkg.name, 'ai-agent-platform-desktop');
  assert.strictEqual(pkg.productName, undefined);
  assert.strictEqual(pkg.build.appId, 'com.aiagentplatform.desktop');
});

// ---------------------------------------------------------------------------
// Session storage wiring.
// ---------------------------------------------------------------------------
test('every local module main.js/preload.js require()s is packaged (a missing file breaks the shipped app only)', () => {
  const shipped = new Set(pkg.build.files);
  for (const entry of ['main.js', 'preload.js']) {
    const src = fs.readFileSync(path.join(root, entry), 'utf8');
    for (const m of src.matchAll(/require\('\.\/([\w.-]+)'\)/g)) {
      const file = m[1].endsWith('.js') ? m[1] : `${m[1]}.js`;
      assert.ok(shipped.has(file), `${entry} requires ./${m[1]} but build.files does not ship ${file}`);
      assert.ok(fs.existsSync(path.join(root, file)), `${file} does not exist`);
    }
  }
});

test('the session store has no plaintext path: main.js only uses secure-store and gates IPC by sender origin', () => {
  assert.match(main, /createSecureStore\(\{ safeStorage,/);
  assert.ok(!/writeFileSync/.test(main), 'main.js must not write files itself (session data goes through secure-store.js)');
  for (const ch of ['secure:get', 'secure:set', 'secure:remove']) {
    const line = main.split('\n').find((l) => l.includes(`'${ch}'`));
    assert.ok(line && line.includes('trusted(e)'), `${ch} is not gated by the sender-origin check`);
  }
  const store = fs.readFileSync(path.join(root, 'secure-store.js'), 'utf8');
  assert.match(store, /basic_text/);
  assert.ok(!/setUsePlainTextEncryption/.test(store + main), 'plain-text encryption must never be enabled');
});

test('preload exposes the credential bridge without widening it', () => {
  const preload = fs.readFileSync(path.join(root, 'preload.js'), 'utf8');
  for (const fn of ['secureGet', 'secureSet', 'secureRemove']) assert.match(preload, new RegExp(`${fn}:`));
  assert.ok(!/ipcRenderer\.(sendSync|on\('secure)/.test(preload));
});

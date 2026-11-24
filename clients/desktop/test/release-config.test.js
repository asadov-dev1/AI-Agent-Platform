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

test('install directory has no whitespace (Chromium splits the sandbox helper path on it)', () => {
  // /opt/${sanitizedProductName}/chrome-sandbox is run through
  // CommandLine::PrependWrapper, which splits on spaces: a product name with a
  // space makes every launch abort with "failed to execvp: /opt/AI".
  assert.doesNotMatch(pkg.build.productName, /\s/);
  assert.strictEqual(pkg.build.linux.desktop.Name, 'AI Agent Platform'); // display name unchanged
});

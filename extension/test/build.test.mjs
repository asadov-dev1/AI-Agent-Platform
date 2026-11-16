import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { build, mergeManifest } from '../scripts/build.mjs';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const chrome = build('chrome');
const firefox = build('firefox');

test('manifest merge concatenates arrays and merges objects', () => {
  assert.deepEqual(mergeManifest({ a: [1], o: { x: 1 } }, { a: [1, 2], o: { y: 2 } }), { a: [1, 2], o: { x: 1, y: 2 } });
});

test('both targets are least-privilege: no standing page access, no page-reachable surface', () => {
  for (const m of [chrome, firefox]) {
    assert.equal(m.manifest_version, 3);
    assert.equal(m.content_scripts, undefined, 'no always-on content scripts: no silent capture');
    assert.equal(m.host_permissions, undefined, 'host access is requested at runtime for the platform origin only');
    assert.equal(m.externally_connectable, undefined);
    assert.equal(m.web_accessible_resources, undefined);
    for (const p of [...(m.permissions ?? []), ...(m.optional_host_permissions ?? [])]) {
      assert.ok(!/all_urls|^\*:\/\/|tabs|history|cookies|webRequest|clipboard|downloads|nativeMessaging|identity/.test(p), p);
    }
    assert.ok(m.permissions.includes('activeTab') && m.permissions.includes('scripting'));
    assert.match(m.content_security_policy.extension_pages, /script-src 'self'/);
    assert.ok(!/unsafe-/.test(m.content_security_policy.extension_pages));
  }
});

test('browser-specific entries', () => {
  assert.equal(chrome.background.service_worker, 'background.js');
  assert.ok(chrome.permissions.includes('sidePanel') && chrome.side_panel.default_path);
  assert.deepEqual(firefox.background.scripts, ['background.js']);
  assert.ok(firefox.sidebar_action.default_panel && firefox.browser_specific_settings.gecko.id);
  assert.ok(!firefox.permissions.includes('sidePanel'));
});

test('every referenced file exists in each build and zips are well-formed', () => {
  for (const t of ['chrome', 'firefox']) {
    const dir = join(root, 'dist', t);
    const m = JSON.parse(readFileSync(join(dir, 'manifest.json'), 'utf8'));
    const refs = [...Object.values(m.icons), m.options_ui.page, m.side_panel?.default_path, m.sidebar_action?.default_panel, m.background.service_worker, ...(m.background.scripts ?? [])].filter(Boolean);
    for (const r of refs) assert.ok(statSync(join(dir, r)).isFile(), `${t}: ${r}`);
    const zipFile = readFileSync(join(root, 'dist', `ai-agent-platform-${t}-${m.version}.zip`));
    assert.equal(zipFile.readUInt32LE(0), 0x04034b50);
    assert.equal(zipFile.readUInt32LE(zipFile.length - 22), 0x06054b50);
    assert.ok(readdirSync(dir).includes('background.js'));
  }
});

test('no source writes untrusted text as HTML', () => {
  const walk = (d) => readdirSync(d).flatMap((n) => (statSync(join(d, n)).isDirectory() ? walk(join(d, n)) : [join(d, n)]));
  for (const f of walk(join(root, 'src')).filter((p) => p.endsWith('.js'))) {
    const src = readFileSync(f, 'utf8');
    assert.ok(!/innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|new Function/.test(src), f);
  }
});

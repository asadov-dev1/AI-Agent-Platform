const test = require('node:test');
const assert = require('node:assert');
const path = require('node:path');

function load(env) {
  const saved = { ...process.env };
  delete process.env.AI_AGENT_APP_URL;
  delete process.env.AI_AGENT_ALLOW_LOOPBACK;
  Object.assign(process.env, env);
  delete require.cache[require.resolve('../capacitor.config.js')];
  try { return require(path.join('..', 'capacitor.config.js')); } finally {
    process.env = saved;
  }
}

test('refuses to build without an explicit server origin', () => {
  assert.throws(() => load({}), /AI_AGENT_APP_URL is required/);
});
test('https origin is used verbatim, cleartext off, navigation pinned to the host', () => {
  const c = load({ AI_AGENT_APP_URL: 'https://chat.example.org' });
  assert.deepStrictEqual(c.server, { url: 'https://chat.example.org', cleartext: false, allowNavigation: ['chat.example.org'] });
});
test('http is rejected unless it is an explicit emulator/loopback dev build', () => {
  assert.throws(() => load({ AI_AGENT_APP_URL: 'http://10.0.2.2:3000' }), /https/);
  const c = load({ AI_AGENT_APP_URL: 'http://10.0.2.2:3000', AI_AGENT_ALLOW_LOOPBACK: '1' });
  assert.strictEqual(c.server.cleartext, true);
  assert.throws(() => load({ AI_AGENT_APP_URL: 'http://evil.example', AI_AGENT_ALLOW_LOOPBACK: '1' }), /https/);
});

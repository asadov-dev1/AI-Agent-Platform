const test = require('node:test');
const assert = require('node:assert');
const { resolveAppUrl } = require('../app-url');

test('requires a configured origin (no placeholder default)', () => {
  assert.throws(() => resolveAppUrl(undefined), /required/);
  assert.throws(() => resolveAppUrl(''), /required/);
});
test('https accepted, trailing slash normalised', () => {
  assert.strictEqual(resolveAppUrl('https://chat.example.org/'), 'https://chat.example.org');
});
test('plain http only for loopback and only when explicitly allowed', () => {
  assert.throws(() => resolveAppUrl('http://localhost:3000'), /https/);
  assert.strictEqual(resolveAppUrl('http://localhost:3000', { allowInsecureLoopback: true }), 'http://localhost:3000');
  assert.throws(() => resolveAppUrl('http://evil.example', { allowInsecureLoopback: true }), /https/);
  assert.throws(() => resolveAppUrl('javascript:alert(1)'), /https/);
});

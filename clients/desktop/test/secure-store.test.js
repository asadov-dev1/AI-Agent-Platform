// Session storage for the desktop shell: store, restore, expire, clear, and every
// "the keyring is not usable" case. safeStorage is a fake (an in-memory reversible
// transform standing in for the OS keyring) so these run anywhere; they prove the
// store's own behaviour, NOT the OS keyring. Real-keyring behaviour is covered
// separately (scripts/desktop_secure_store_verify.sh for "no keyring"; a real
// Secret Service session is NOT TESTED, see the release report).
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { createSecureStore } = require('../secure-store');

const KEY = 'ai_agent_platform_refresh_token';
const TOKEN = 'rt.9f8e7d6c5b4a39281706.REFRESH-SECRET';

function fakeSafeStorage(opts = {}) {
  // Stand-in for the OS keyring: a keyring-specific reversible transform. A
  // ciphertext made under one keyring cannot be decrypted under another.
  const state = { available: true, backend: 'gnome_libsecret', throwAvailability: false, keyring: 'ring-A', ...opts };
  const xor = (buf) => { const key = Buffer.from(state.keyring); return Buffer.from(buf.map((b, i) => b ^ key[i % key.length] ^ 0xa5)); };
  return {
    state,
    isEncryptionAvailable() { if (state.throwAvailability) throw new Error('dbus down'); return state.available; },
    getSelectedStorageBackend() { return state.backend; },
    encryptString(s) {
      if (!state.available) throw new Error('Encryption is not available.');
      return Buffer.concat([Buffer.from(`v1:${state.keyring}:`), xor(Buffer.from(s, 'utf8'))]);
    },
    decryptString(buf) {
      const header = `v1:${state.keyring}:`;
      if (buf.subarray(0, header.length).toString() !== header) throw new Error('Decryption failed: ciphertext from another keyring');
      return xor(buf.subarray(header.length)).toString('utf8');
    },
  };
}

function sandbox(t, safe = fakeSafeStorage(), extra = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'secure-store-test-'));
  t.after(() => { fs.chmodSync(dir, 0o700); fs.rmSync(dir, { recursive: true, force: true }); });
  const filePath = path.join(dir, 'userData', 'secure-store.json');
  const make = (overrides = {}) => createSecureStore({ safeStorage: safe, filePath, platform: 'linux', ...extra, ...overrides });
  return { dir, filePath, safe, store: make(), make };
}
const onDisk = (p) => fs.readFileSync(p, 'utf8');

// ---------------------------------------------------------------- store / restore
test('store: the token is encrypted at rest, the file is 0600, nothing else is left behind', (t) => {
  const { store, filePath } = sandbox(t);
  assert.strictEqual(store.set(KEY, TOKEN), true);
  const raw = onDisk(filePath);
  assert.ok(!raw.includes(TOKEN) && !raw.includes('REFRESH-SECRET'), 'plaintext token on disk');
  assert.ok(!raw.includes(Buffer.from(TOKEN).toString('base64')), 'base64 of the plaintext on disk');
  assert.strictEqual(fs.statSync(filePath).mode & 0o777, 0o600);
  assert.strictEqual(fs.statSync(path.dirname(filePath)).mode & 0o077, 0, 'user-data dir must not be group/world accessible');
  assert.deepStrictEqual(fs.readdirSync(path.dirname(filePath)), ['secure-store.json'], 'temp file left behind');
});

test('restore: a new process (new store instance) reads the same session back', (t) => {
  const { store, make } = sandbox(t);
  store.set(KEY, TOKEN);
  assert.strictEqual(make().get(KEY), TOKEN);
});

test('rotation: storing a new refresh token replaces the old one', (t) => {
  const { store, make } = sandbox(t);
  store.set(KEY, TOKEN);
  store.set(KEY, 'rt.rotated.NEW-SECRET');
  assert.strictEqual(make().get(KEY), 'rt.rotated.NEW-SECRET');
});

test('restore: nothing stored yet returns null (first launch)', (t) => {
  const { store } = sandbox(t);
  assert.strictEqual(store.get(KEY), null);
});

// ---------------------------------------------------------------- expire / clear
test('clear: remove deletes the session and a later restore finds nothing', (t) => {
  const { store, make, filePath } = sandbox(t);
  store.set(KEY, TOKEN);
  assert.strictEqual(store.remove(KEY), true);
  assert.strictEqual(make().get(KEY), null);
  assert.ok(!onDisk(filePath).includes(KEY));
});

test('clear: removing an absent entry is a harmless no-op', (t) => {
  const { store } = sandbox(t);
  assert.strictEqual(store.remove(KEY), false);
});

test('clear: remove works even when the keyring is unavailable (logout must always clear)', (t) => {
  const { store, safe } = sandbox(t);
  store.set(KEY, TOKEN);
  safe.state.available = false;
  assert.strictEqual(store.remove(KEY), true);
  safe.state.available = true;
  assert.strictEqual(store.get(KEY), null);
});

test('expiry: when the server rejects the restored token the client clears it and the next launch starts signed out', (t) => {
  // The refresh token's lifetime is enforced by the API; the shell's part is to
  // discard the stored copy once the API refuses it (auth-provider.tsx calls
  // secureRemove). This walks that sequence against the real store.
  const { store, make } = sandbox(t);
  store.set(KEY, TOKEN);
  const restored = make().get(KEY);
  assert.strictEqual(restored, TOKEN);
  const serverAccepts = false; // expired or revoked
  if (!serverAccepts) make().remove(KEY);
  assert.strictEqual(make().get(KEY), null);
});

// ---------------------------------------------------------------- keyring unavailable
test('no keyring: set stores nothing, creates no file, and says so', (t) => {
  const { store, safe, filePath } = sandbox(t);
  safe.state.available = false;
  assert.strictEqual(store.unavailableReason(), 'unavailable');
  assert.strictEqual(store.set(KEY, TOKEN), false);
  assert.ok(!fs.existsSync(filePath) && !fs.existsSync(path.dirname(filePath)), 'something was written without a keyring');
  assert.strictEqual(store.get(KEY), null);
});

test('locked keyring: the entry is kept and restores once the keyring is back', (t) => {
  const { store, safe } = sandbox(t);
  store.set(KEY, TOKEN);
  safe.state.available = false;
  assert.strictEqual(store.get(KEY), null);
  safe.state.available = true;
  assert.strictEqual(store.get(KEY), TOKEN);
});

test('linux basic_text backend (hard-coded key, not a keyring) is refused', (t) => {
  const { store, safe, filePath } = sandbox(t);
  safe.state.backend = 'basic_text';
  assert.strictEqual(store.unavailableReason(), 'weak-backend');
  assert.strictEqual(store.set(KEY, TOKEN), false);
  assert.ok(!fs.existsSync(filePath));
});

test('linux unknown backend is refused; real keyrings are accepted', (t) => {
  const { make, safe } = sandbox(t);
  safe.state.backend = 'unknown';
  assert.strictEqual(make().unavailableReason(), 'weak-backend');
  for (const backend of ['gnome_libsecret', 'kwallet', 'kwallet5', 'kwallet6']) {
    safe.state.backend = backend;
    assert.strictEqual(make().unavailableReason(), null, backend);
  }
});

test('macOS and Windows do not consult the Linux backend name', (t) => {
  const { make, safe } = sandbox(t);
  safe.state.backend = 'basic_text'; // meaningless off Linux
  for (const platform of ['darwin', 'win32']) assert.strictEqual(make({ platform }).unavailableReason(), null);
});

test('keyring API errors (dbus down) never throw out of get and block set', (t) => {
  const { store, safe, filePath } = sandbox(t);
  store.set(KEY, TOKEN);
  safe.state.throwAvailability = true;
  assert.strictEqual(store.unavailableReason(), 'keyring-error');
  assert.strictEqual(store.get(KEY), null);
  assert.strictEqual(store.set(KEY, 'other'), false);
  safe.state.throwAvailability = false;
  assert.strictEqual(store.get(KEY), TOKEN, 'a failed write attempt must not have damaged the entry');
  assert.ok(onDisk(filePath));
});

test('a ciphertext from a different keyring (profile moved, keyring reset) restores as null, not a crash', (t) => {
  const safe = fakeSafeStorage();
  const { store } = sandbox(t, safe);
  store.set(KEY, TOKEN);
  safe.state.keyring = 'ring-B';
  assert.strictEqual(store.get(KEY), null);
});

// ---------------------------------------------------------------- corrupt data / validation
test('corrupt, truncated or hostile store files read as empty and are recoverable', (t) => {
  const { store, filePath } = sandbox(t);
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  for (const junk of ['', '{', 'null', '[]', '"str"', '{"ai_agent_platform_refresh_token": 5}', '{"__proto__": "x"}']) {
    fs.writeFileSync(filePath, junk);
    assert.strictEqual(store.get(KEY), null, junk);
  }
  assert.strictEqual(store.set(KEY, TOKEN), true);
  assert.strictEqual(store.get(KEY), TOKEN);
  assert.strictEqual({}.polluted, undefined);
});

test('keys and values are validated (the renderer is remote content)', (t) => {
  const { store } = sandbox(t);
  for (const bad of ['', '__proto__ ', '../etc/passwd', 'a b', 'x'.repeat(129), 5, null, undefined, {}]) {
    assert.throws(() => store.set(bad, 'v'), TypeError, String(bad));
    assert.throws(() => store.get(bad), TypeError, String(bad));
    assert.throws(() => store.remove(bad), TypeError, String(bad));
  }
  for (const bad of ['', 5, null, undefined, {}, 'x'.repeat(8193)]) assert.throws(() => store.set(KEY, bad), TypeError, String(bad));
  // '__proto__' matches the key pattern but is stored as a plain own property, never the prototype.
  assert.strictEqual(store.set('__proto__', 'v'), true);
  assert.strictEqual(store.get('__proto__'), 'v');
  assert.strictEqual(Object.getPrototypeOf({}).v, undefined);
});

// ---------------------------------------------------------------- I/O and permission errors
function faultyFs(fault) {
  const real = fs;
  return new Proxy(real, { get(target, prop) {
    if (prop === fault.op) return (...args) => { const err = new Error(fault.message); err.code = fault.code; throw err; };
    return target[prop].bind(target);
  } });
}

for (const fault of [
  { op: 'openSync', code: 'EACCES', message: 'EACCES: permission denied, open' },
  { op: 'writeSync', code: 'ENOSPC', message: 'ENOSPC: no space left on device' },
  { op: 'fsyncSync', code: 'EIO', message: 'EIO: i/o error' },
  { op: 'renameSync', code: 'EACCES', message: 'EACCES: permission denied, rename' },
  { op: 'mkdirSync', code: 'EACCES', message: 'EACCES: permission denied, mkdir' },
]) {
  test(`write failure (${fault.code} in ${fault.op}): set throws, the previous session survives, no temp file remains`, (t) => {
    const { store, filePath, make } = sandbox(t);
    store.set(KEY, TOKEN);
    const before = onDisk(filePath);
    const broken = make({ fsImpl: faultyFs(fault) });
    assert.throws(() => broken.set(KEY, 'rt.new'), (e) => e.code === fault.code);
    assert.strictEqual(onDisk(filePath), before, 'a failed write must not touch the existing file');
    assert.strictEqual(make().get(KEY), TOKEN);
    assert.deepStrictEqual(fs.readdirSync(path.dirname(filePath)), ['secure-store.json'], 'temp file left behind');
  });
}

test('a read-only user-data directory makes set fail loudly and never falls back to another location', { skip: process.getuid && process.getuid() === 0 ? 'root ignores directory permissions' : false }, (t) => {
  const { store, filePath, dir } = sandbox(t);
  store.set(KEY, TOKEN);
  const ud = path.dirname(filePath);
  fs.chmodSync(ud, 0o500);
  assert.throws(() => store.set(KEY, 'rt.new'), (e) => e.code === 'EACCES');
  fs.chmodSync(ud, 0o700);
  assert.strictEqual(store.get(KEY), TOKEN);
  assert.deepStrictEqual(fs.readdirSync(dir), ['userData'], 'nothing written outside the user-data directory');
});

test('an unreadable store file restores as null (no crash, no plaintext) ', { skip: process.getuid && process.getuid() === 0 ? 'root ignores file permissions' : false }, (t) => {
  const { store, filePath } = sandbox(t);
  store.set(KEY, TOKEN);
  fs.chmodSync(filePath, 0o000);
  assert.strictEqual(store.get(KEY), null);
  fs.chmodSync(filePath, 0o600);
  assert.strictEqual(store.get(KEY), TOKEN);
});

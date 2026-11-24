'use strict';
// OS-protected storage for the desktop session (the rotating refresh token).
//
// Values are encrypted with Electron's safeStorage (macOS Keychain, Windows
// DPAPI, Linux Secret Service / KWallet through libsecret) and the ciphertext is
// kept in a 0600 file in the app's user-data directory. There is NO plaintext
// or weak fallback, by design:
//   - no usable OS keyring            -> nothing is written, reads return null
//   - Linux "basic_text" backend       -> treated as unavailable (Chromium falls
//     back to a hard-coded key when no keyring exists; that is not protection)
// The user then simply signs in again. This module has no Electron import so it
// is unit-tested with an injected safeStorage (test/secure-store.test.js).
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

const KEY_PATTERN = /^[A-Za-z0-9_.-]{1,128}$/;
const MAX_VALUE_BYTES = 8192;
// Linux backends that are not a real credential store.
const WEAK_BACKENDS = new Set(['basic_text', 'unknown']);

function createSecureStore({ safeStorage, filePath, platform = process.platform, fsImpl = fs }) {
  /** null when encryption is usable, otherwise the reason it is not. */
  function unavailableReason() {
    let available = false;
    try { available = safeStorage.isEncryptionAvailable(); } catch { return 'keyring-error'; }
    if (!available) return 'unavailable';
    if (platform === 'linux' && typeof safeStorage.getSelectedStorageBackend === 'function') {
      let backend = 'unknown';
      try { backend = safeStorage.getSelectedStorageBackend(); } catch { return 'keyring-error'; }
      if (WEAK_BACKENDS.has(backend)) return 'weak-backend';
    }
    return null;
  }

  function checkKey(key) {
    if (typeof key !== 'string' || !KEY_PATTERN.test(key)) throw new TypeError('invalid secure-store key');
  }

  function readAll() {
    const out = Object.create(null);
    let parsed;
    try { parsed = JSON.parse(fsImpl.readFileSync(filePath, 'utf8')); } catch { return out; } // missing or corrupt
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) return out;
    for (const [k, v] of Object.entries(parsed)) if (typeof v === 'string' && KEY_PATTERN.test(k)) out[k] = v;
    return out;
  }

  // Write to a sibling temp file and rename: a crash or a full disk leaves the
  // previous file intact instead of a truncated one, and the mode is always 0600.
  function writeAll(data) {
    const dir = path.dirname(filePath);
    fsImpl.mkdirSync(dir, { recursive: true, mode: 0o700 });
    const tmp = path.join(dir, `.secure-store.${process.pid}.${crypto.randomBytes(6).toString('hex')}.tmp`);
    try {
      const fd = fsImpl.openSync(tmp, 'wx', 0o600);
      try {
        fsImpl.writeSync(fd, JSON.stringify(data));
        fsImpl.fsyncSync(fd);
      } finally {
        fsImpl.closeSync(fd);
      }
      fsImpl.renameSync(tmp, filePath);
    } catch (err) {
      try { fsImpl.unlinkSync(tmp); } catch { /* never created */ }
      throw err;
    }
  }

  return {
    /** Why secrets cannot be stored right now, or null. */
    unavailableReason,

    /** The decrypted value, or null if absent, unreadable or the keyring is unavailable. */
    get(key) {
      checkKey(key);
      const raw = readAll()[key];
      if (!raw || unavailableReason()) return null; // keep the entry: a locked keyring may unlock later
      try { return safeStorage.decryptString(Buffer.from(raw, 'base64')); } catch { return null; }
    },

    /** true if stored; false (nothing written) if the keyring is unavailable. Throws on I/O errors. */
    set(key, value) {
      checkKey(key);
      if (typeof value !== 'string' || value.length === 0 || Buffer.byteLength(value) > MAX_VALUE_BYTES) {
        throw new TypeError('invalid secure-store value');
      }
      if (unavailableReason()) return false;
      const data = readAll();
      data[key] = safeStorage.encryptString(value).toString('base64');
      writeAll(data);
      return true;
    },

    /** Deletes the entry; works without a keyring (removing never needs decryption). Throws on I/O errors. */
    remove(key) {
      checkKey(key);
      const data = readAll();
      if (!(key in data)) return false;
      delete data[key];
      writeAll(data);
      return true;
    },
  };
}

module.exports = { createSecureStore, KEY_PATTERN, MAX_VALUE_BYTES };

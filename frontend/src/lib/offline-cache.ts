/**
 * Offline READ access for the conversation list and conversation messages.
 *
 * - Read-only: only GET responses of an allowlisted set of paths are kept;
 *   writes are never queued or replayed offline.
 * - Served only when the network is unreachable (fetch threw), never when
 *   the server answered -- a 401/403/404 always wins over the cache.
 * - Bound to one user (the access token's `sub`): another user's session
 *   wipes it, and sign-out / session end clears it.
 * - sessionStorage, not localStorage: nothing outlives the tab, so private
 *   conversation text is not left on disk for the next person on the device.
 * - Bounded: at most MAX_ENTRIES responses, oldest evicted first.
 */
const PREFIX = 'aap_offline:';
const OWNER_KEY = `${PREFIX}owner`;
const INDEX_KEY = `${PREFIX}index`;
const MAX_ENTRIES = 30;

const CACHEABLE = [
  /^\/api\/v1\/conversations(\?.*)?$/,
  /^\/api\/v1\/conversations\/\d+\/messages(\?.*)?$/,
];

export function isCacheablePath(path: string): boolean {
  return CACHEABLE.some((pattern) => pattern.test(path));
}

function storage(): Storage | null {
  try {
    return typeof window === 'undefined' ? null : window.sessionStorage;
  } catch {
    return null;
  }
}

/** The JWT subject; the token is not verified -- it only partitions this cache. */
export function tokenSubject(accessToken: string): string | null {
  try {
    const payload = accessToken.split('.')[1];
    if (!payload) return null;
    const json = JSON.parse(atob(payload.replace(/-/g, '+').replace(/_/g, '/')));
    return json && (typeof json.sub === 'string' || typeof json.sub === 'number') ? String(json.sub) : null;
  } catch {
    return null;
  }
}

export function clearOfflineCache(): void {
  const store = storage();
  if (!store) return;
  const keys: string[] = [];
  for (let i = 0; i < store.length; i += 1) {
    const key = store.key(i);
    if (key && key.startsWith(PREFIX)) keys.push(key);
  }
  keys.forEach((key) => store.removeItem(key));
}

function ensureOwner(store: Storage, owner: string): void {
  if (store.getItem(OWNER_KEY) !== owner) {
    clearOfflineCache();
    store.setItem(OWNER_KEY, owner);
  }
}

export function rememberResponse(accessToken: string, path: string, data: unknown): void {
  const store = storage();
  const owner = tokenSubject(accessToken);
  if (!store || !owner || !isCacheablePath(path)) return;
  try {
    ensureOwner(store, owner);
    const index: string[] = JSON.parse(store.getItem(INDEX_KEY) ?? '[]').filter((p: string) => p !== path);
    index.push(path);
    while (index.length > MAX_ENTRIES) {
      store.removeItem(PREFIX + index.shift());
    }
    store.setItem(PREFIX + path, JSON.stringify(data));
    store.setItem(INDEX_KEY, JSON.stringify(index));
  } catch {
    // Quota exceeded or storage disabled: offline reads are best-effort.
    clearOfflineCache();
  }
}

export function cachedResponse<T>(accessToken: string, path: string): T | undefined {
  const store = storage();
  const owner = tokenSubject(accessToken);
  if (!store || !owner || !isCacheablePath(path) || store.getItem(OWNER_KEY) !== owner) return undefined;
  const raw = store.getItem(PREFIX + path);
  if (raw === null) return undefined;
  try {
    return JSON.parse(raw) as T;
  } catch {
    return undefined;
  }
}

/** fetch() rejects with TypeError when the network is unreachable. */
export function isNetworkFailure(error: unknown): boolean {
  return error instanceof TypeError;
}

// Client for the platform's HTTP API. Runs ONLY in extension contexts
// (background, side panel, options, confirm window) -- never in a content
// script and never in page context, so the key is unreachable by page scripts.

export class PlatformError extends Error {
  constructor(message, status, code) {
    super(message);
    this.name = 'PlatformError';
    this.status = status;
    this.code = code;
  }
}

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]']);

/** Returns the origin of a platform URL, or throws. HTTPS is required except
 * for loopback development servers, so credentials never cross plaintext. */
export function normalizeBaseUrl(input) {
  let url;
  try {
    url = new URL(String(input).trim());
  } catch {
    throw new PlatformError('Enter a full URL such as https://platform.example.com', 0, 'bad_url');
  }
  if (url.username || url.password) throw new PlatformError('The URL must not contain credentials', 0, 'bad_url');
  const secure = url.protocol === 'https:' || (url.protocol === 'http:' && LOCAL_HOSTS.has(url.hostname));
  if (!secure) throw new PlatformError('The platform URL must use https (http is only allowed for localhost)', 0, 'insecure_url');
  return url.origin;
}

/** The host-permission match pattern for a platform origin.
 * Chrome matches the port, so it gets exactly `origin/*`. Firefox accepts a
 * port-qualified pattern and lists it as granted, but never matches it
 * (Mozilla bug 1362809), so every request stays CORS-blocked. Firefox therefore
 * gets the same scheme and host without the port. That is the narrowest
 * pattern Firefox honours. */
export function originPermissionPattern(origin, browserName) {
  const url = new URL(normalizeBaseUrl(origin));
  return browserName === 'firefox' ? `${url.protocol}//${url.hostname}/*` : `${url.origin}/*`;
}

export async function request(baseUrl, path, { method = 'GET', key = null, body, timeoutMs = 20000, fetchImpl = fetch } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  const headers = { Accept: 'application/json' };
  if (key) headers.Authorization = `Bearer ${key}`;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  let response;
  try {
    response = await fetchImpl(`${normalizeBaseUrl(baseUrl)}${path}`, {
      method, headers, body: body === undefined ? undefined : JSON.stringify(body),
      credentials: 'omit', redirect: 'error', cache: 'no-store', signal: controller.signal,
    });
  } catch (error) {
    if (error instanceof PlatformError) throw error;
    throw new PlatformError(error?.name === 'AbortError' ? 'The platform did not respond in time' : 'The platform could not be reached', 0, 'network');
  } finally {
    clearTimeout(timer);
  }
  if (response.status === 204) return null;
  let data = null;
  try {
    data = await response.json();
  } catch { /* non-JSON body */ }
  if (!response.ok) {
    const message = (data && (data.message || data.detail)) || `Request failed (${response.status})`;
    throw new PlatformError(typeof message === 'string' ? message : 'Request failed', response.status, data?.error ?? null);
  }
  return data;
}

export const startPairing = (base, browser, deviceName, version) =>
  request(base, '/api/v1/extension/pairing', { method: 'POST', body: { browser, device_name: deviceName, extension_version: version } });
export const pollPairing = (base, deviceCode) =>
  request(base, '/api/v1/extension/pairing/token', { method: 'POST', body: { device_code: deviceCode } });
export const getStatus = (base, key) => request(base, '/api/v1/extension/status', { key });
export const sendAction = (base, key, payload) => request(base, '/api/v1/extension/actions', { method: 'POST', key, body: payload });
export const getTasks = (base, key) => request(base, '/api/v1/extension/tasks', { key });
export const listConversations = (base, key) => request(base, '/api/v1/conversations?limit=20', { key });
export const listMessages = (base, key, id) => request(base, `/api/v1/conversations/${id}/messages?limit=200`, { key });
export const postMessage = (base, key, id, content) =>
  request(base, `/api/v1/conversations/${id}/messages`, { method: 'POST', key, body: { content } });
export const deleteConnection = (base, key) => request(base, '/api/v1/extension/status', { method: 'DELETE', key });

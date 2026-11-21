import { api } from './browser.js';

// chrome.storage.local is reachable only from extension contexts (content
// scripts are never granted access: see manifest). The key lives here and
// nowhere else; it is never written to the DOM, logs or messages.
const DEFAULTS = { baseUrl: null, key: null, connectionId: null, browser: null, domainConsent: {}, serverRules: {}, permissions: null, projects: [], lastConversationId: null, lastResult: null };

export async function load() {
  const stored = await api.storage.local.get(Object.keys(DEFAULTS));
  return { ...DEFAULTS, ...stored };
}
export const save = (patch) => api.storage.local.set(patch);
export const clearConnection = () => api.storage.local.set({ key: null, connectionId: null, permissions: null, serverRules: {}, projects: [] });
export const isConnected = (s) => Boolean(s.baseUrl && s.key);

/** The consent state for page content on `host`:
 * 'blocked' (server or local block) | 'allowed' (server allow rule or the user's
 * saved "always" choice) | 'ask' (show the preview every time). */
export function pageContentPolicy(state, host, matchingRule) {
  const server = matchingRule(host, state.serverRules);
  if (server === 'block') return 'blocked';
  if (!state.permissions?.page_content) return 'not_permitted';
  if (server === 'allow' || state.domainConsent?.[host] === 'always') return 'allowed';
  return 'ask';
}

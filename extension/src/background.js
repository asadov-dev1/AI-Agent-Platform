// Background (Chrome service worker / Firefox event page). Owns the context
// menus, page capture on explicit user gesture, consent, and every call that
// carries the platform key. Pages and content scripts can never reach it:
// no externally_connectable, no registered content scripts, and runtime
// messages are accepted only from this extension's own pages.
import { api } from './lib/browser.js';
import { capturePage } from './lib/capture.js';
import { cleanUrl, hostOf, matchingRule } from './lib/domains.js';
import { PlatformError, getStatus, sendAction } from './lib/platform-api.js';
import { redact, totalRedactions } from './lib/redact.js';
import { clearConnection, isConnected, load, pageContentPolicy, save } from './lib/storage.js';

const MENU_ITEMS = [
  { id: 'summarize', title: 'Summarize with AI Agent Platform' },
  { id: 'explain', title: 'Explain with AI Agent Platform' },
  { id: 'research', title: 'Research with AI Agent Platform' },
  { id: 'save_memory', title: 'Save to AI Agent Platform memory' },
  { id: 'send_project', title: 'Send to a project…' },
];
const PENDING_TTL_MS = 10 * 60 * 1000;
const sessionStore = api.storage.session ?? api.storage.local;

async function purgeStalePending() {
  const all = await sessionStore.get(null);
  const stale = Object.keys(all).filter((k) => k.startsWith('pending:') && Date.now() - all[k].created > PENDING_TTL_MS);
  if (stale.length) await sessionStore.remove(stale);
}

function createMenus() {
  api.contextMenus.removeAll(() => {
    for (const item of MENU_ITEMS) {
      api.contextMenus.create({ id: item.id, title: item.title, contexts: ['selection', 'page'] });
    }
  });
}
api.runtime.onInstalled.addListener(() => {
  createMenus();
  api.sidePanel?.setPanelBehavior?.({ openPanelOnActionClick: true });
});
api.runtime.onStartup?.addListener(() => {
  api.sidePanel?.setPanelBehavior?.({ openPanelOnActionClick: true });
  void purgeStalePending();
});

async function report(kind, message) {
  await save({ lastResult: { kind, message, at: Date.now() } });
  api.action.setBadgeBackgroundColor?.({ color: kind === 'ok' ? '#1a7f37' : '#b42318' });
  api.action.setBadgeText({ text: kind === 'ok' ? '✓' : '!' });
  setTimeout(() => api.action.setBadgeText({ text: '' }), 8000);
}

function openPanel(tab) {
  // Needs a user gesture; the context-menu click provides it. Best effort.
  try {
    if (api.sidePanel?.open && tab?.id !== undefined) void api.sidePanel.open({ tabId: tab.id });
    else if (api.sidebarAction?.open) void api.sidebarAction.open();
  } catch { /* panel already open or gesture expired */ }
}

async function capture(tab, info) {
  const [{ result }] = await api.scripting.executeScript({ target: { tabId: tab.id }, func: capturePage, args: [60000] });
  return { ...result, selected_text: info.selectionText ? info.selectionText.trim() : '' };
}

function buildPayload(action, page, { selection, pageContent, instruction, projectId, host }) {
  const sel = redact(selection || '');
  const body = redact(pageContent || '');
  const title = redact(page.title || '').text.slice(0, 500);
  const counts = {};
  for (const c of [sel.counts, body.counts]) for (const [k, v] of Object.entries(c)) counts[k] = (counts[k] ?? 0) + v;
  return {
    counts,
    payload: {
      action, url: cleanUrl(page.url),
      context: { title, ...(sel.text ? { selected_text: sel.text } : {}), ...(body.text ? { page_content: body.text } : {}) },
      consent: { selection: Boolean(sel.text), page_content: Boolean(body.text) },
      ...(instruction ? { instruction } : {}),
      ...(projectId ? { project_id: projectId } : {}),
    },
    host,
  };
}

async function submit(state, payload, counts) {
  try {
    const result = await sendAction(state.baseUrl, state.key, payload);
    await save({ lastConversationId: result.conversation_id ?? state.lastConversationId });
    const parts = [`Sent (${payload.action.replace('_', ' ')})`];
    if (totalRedactions(counts) || totalRedactions(result.redactions ?? {})) parts.push('sensitive data was removed first');
    if (result.truncated) parts.push('long content was shortened');
    await report('ok', parts.join(' — '));
    return result;
  } catch (error) {
    if (error instanceof PlatformError && error.status === 401) {
      await clearConnection();
      await report('error', 'The platform connection was revoked or expired. Reconnect in the extension options.');
    } else {
      await report('error', error instanceof PlatformError ? error.message : 'The action failed');
    }
    throw error;
  }
}

async function refreshStatus(state) {
  try {
    const status = await getStatus(state.baseUrl, state.key);
    await save({ permissions: status.permissions, serverRules: status.domain_rules, projects: status.projects });
    return { ...state, permissions: status.permissions, serverRules: status.domain_rules, projects: status.projects };
  } catch (error) {
    if (error instanceof PlatformError && error.status === 401) {
      await clearConnection();
      await report('error', 'The platform connection was revoked or expired. Reconnect in the extension options.');
      return null;
    }
    return state; // offline: keep the last known rules (blocks stay enforced server-side anyway)
  }
}

async function onMenuClick(info, tab) {
  const action = info.menuItemId;
  if (!MENU_ITEMS.some((m) => m.id === action) || !tab?.id) return;
  openPanel(tab);
  let state = await load();
  if (!isConnected(state)) {
    await report('error', 'Not connected. Open the extension options to connect your account.');
    api.runtime.openOptionsPage();
    return;
  }
  state = await refreshStatus(state);
  if (!state) return;
  const host = hostOf(info.pageUrl || tab.url || '');
  if (!host) return report('error', 'Only regular web pages can be sent.');
  if (!state.permissions?.actions?.includes(action)) return report('error', 'This action is turned off for this browser connection.');
  if (matchingRule(host, state.serverRules) === 'block') return report('error', `${host} is blocked in your platform settings.`);

  const usingSelection = Boolean(info.selectionText && info.selectionText.trim());
  let page;
  try {
    page = await capture(tab, info);
  } catch {
    return report('error', 'This page does not allow the extension to read it.');
  }
  const policy = usingSelection ? 'selection' : pageContentPolicy(state, host, matchingRule);
  if (policy === 'blocked') return report('error', `${host} is blocked.`);
  if (policy === 'not_permitted') return report('error', 'Page content is not permitted for this connection. Enable it in the platform, or select text instead.');

  const needsDialog = action === 'send_project' || policy === 'ask';
  const content = { selection: usingSelection ? page.selected_text : '', pageContent: usingSelection ? '' : page.page_content, host };
  if (!needsDialog) {
    const { payload, counts } = buildPayload(action, page, content);
    if (!payload.context.selected_text && !payload.context.page_content) return report('error', 'Nothing to send.');
    await submit(state, payload, counts).catch(() => {});
    return;
  }
  await purgeStalePending();
  const id = crypto.randomUUID();
  await sessionStore.set({ [`pending:${id}`]: { action, page: { url: page.url, title: page.title }, content, host, created: Date.now(), projects: state.projects } });
  api.windows.create({ url: api.runtime.getURL(`confirm/confirm.html?id=${id}`), type: 'popup', width: 520, height: 720 });
}

api.contextMenus.onClicked.addListener((info, tab) => { void onMenuClick(info, tab); });

// Messages: ONLY from this extension's own pages.
api.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (sender.id !== api.runtime.id || !sender.url?.startsWith(api.runtime.getURL(''))) return false;
  (async () => {
    if (message?.type === 'confirm') {
      const key = `pending:${message.id}`;
      const stored = (await sessionStore.get(key))[key];
      await sessionStore.remove(key);
      if (!stored || Date.now() - stored.created > PENDING_TTL_MS) return sendResponse({ ok: false, error: 'This request expired.' });
      const state = await load();
      if (!isConnected(state)) return sendResponse({ ok: false, error: 'Not connected.' });
      if (message.remember && stored.content.pageContent) {
        await save({ domainConsent: { ...state.domainConsent, [stored.host]: 'always' } });
      }
      const { payload, counts } = buildPayload(stored.action, stored.page, {
        ...stored.content, instruction: String(message.instruction || '').slice(0, 1000),
        projectId: Number.isInteger(message.projectId) ? message.projectId : null,
      });
      try {
        await submit(state, payload, counts);
        sendResponse({ ok: true });
      } catch (error) {
        sendResponse({ ok: false, error: error instanceof PlatformError ? error.message : 'The action failed' });
      }
    } else if (message?.type === 'cancel') {
      await sessionStore.remove(`pending:${message.id}`);
      sendResponse({ ok: true });
    } else {
      sendResponse({ ok: false, error: 'Unknown message' });
    }
  })();
  return true;
});

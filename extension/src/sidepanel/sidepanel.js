import { api } from '../lib/browser.js';
import { PlatformError, getTasks, listConversations, listMessages, postMessage } from '../lib/platform-api.js';
import { clearConnection, isConnected, load, save } from '../lib/storage.js';

const $ = (n) => document.getElementById(n);
let state;
let openConversation = null;
let timer = null;

// Everything from the server is rendered with textContent only: model output
// and page-derived text are untrusted and are never interpreted as HTML.
const el = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };

function banner(text, kind) { const b = $('banner'); b.hidden = !text; b.textContent = text || ''; b.className = kind || ''; }

async function guard(fn) {
  try { return await fn(); } catch (error) {
    if (error instanceof PlatformError && error.status === 401) {
      // Persist the notice: clearConnection() fires storage.onChanged, whose
      // re-render would otherwise wipe a banner set only in the DOM.
      await save({ lastResult: { kind: 'error', message: 'The connection was revoked or expired. Reconnect in the options.', at: Date.now() } });
      await clearConnection(); await render();
    } else banner(error?.message ?? 'Something went wrong', 'error');
    return null;
  }
}

async function loadConversations() {
  const items = await guard(() => listConversations(state.baseUrl, state.key));
  if (!items) return;
  const list = $('conv-list'); list.replaceChildren();
  if (!items.length) list.append(el('li', 'No conversations yet. Use the right-click menu on a page.', 'muted'));
  for (const c of items) {
    const b = el('button', c.title || `Conversation ${c.id}`); b.addEventListener('click', () => openThread(c.id));
    const li = el('li'); li.append(b); list.append(li);
  }
}

async function loadMessages() {
  if (openConversation === null) return;
  const msgs = await guard(() => listMessages(state.baseUrl, state.key, openConversation));
  if (!msgs) return;
  const box = $('messages'); box.replaceChildren();
  for (const m of [...msgs].sort((a, b) => a.id - b.id)) {
    const text = m.role === 'assistant' && m.status !== 'completed' && !m.content ? `(${m.status}…)` : m.content;
    box.append(el('div', text, `msg ${m.role}`));
  }
  const pending = msgs.some((m) => m.status === 'pending' || m.status === 'processing' || m.status === 'running');
  clearTimeout(timer);
  timer = setTimeout(() => { void loadMessages(); void loadApprovals(); }, pending ? 2500 : 8000);
}

function openThread(id) {
  openConversation = id;
  $('conv-list').hidden = true; $('thread').hidden = false;
  void loadMessages();
}

async function loadTasks() {
  const feed = await guard(() => getTasks(state.baseUrl, state.key));
  if (!feed) return;
  const list = $('view-tasks'); list.replaceChildren();
  if (!feed.items.length) list.append(el('li', 'No research or projects yet.', 'muted'));
  for (const t of feed.items) {
    const li = el('li', undefined, 'card');
    li.append(el('b', t.title), el('div', `${t.kind === 'research' ? 'Research' : 'Project'} · ${t.status}${t.progress !== null && t.progress !== undefined ? ` · ${Math.round(t.progress * 100)}%` : ''}`, 'muted'));
    list.append(li);
  }
  showApprovals(feed.pending_approvals);
}

function showApprovals(n) {
  const p = $('approvals');
  p.hidden = !n;
  if (!n) return;
  p.replaceChildren(document.createTextNode(`${n} action(s) are waiting for your approval. `));
  const a = el('a', 'Review in the platform'); a.href = `${state.baseUrl}/chat`; a.target = '_blank'; a.rel = 'noopener noreferrer';
  p.append(a);
}
async function loadApprovals() { const feed = await guard(() => getTasks(state.baseUrl, state.key)); if (feed) showApprovals(feed.pending_approvals); }

function selectTab(name) {
  const conv = name === 'conv';
  $('view-conv').hidden = !conv; $('view-tasks').hidden = conv;
  $('tab-conv').setAttribute('aria-selected', String(conv)); $('tab-tasks').setAttribute('aria-selected', String(!conv));
  if (!conv) void loadTasks();
}

async function render() {
  state = await load();
  const connected = isConnected(state);
  $('connected').hidden = !connected; $('disconnected').hidden = connected;
  if (!state.lastResult) banner('');
  else banner(state.lastResult.message, state.lastResult.kind === 'ok' ? 'ok' : 'error');
  if (!connected) return;
  await loadConversations();
  void loadApprovals();
  if (state.lastConversationId && openConversation === null) openThread(state.lastConversationId);
}

$('open-options').addEventListener('click', () => api.runtime.openOptionsPage());
$('refresh').addEventListener('click', () => { void render(); if (openConversation !== null) void loadMessages(); });
$('tab-conv').addEventListener('click', () => selectTab('conv'));
$('tab-tasks').addEventListener('click', () => selectTab('tasks'));
$('back').addEventListener('click', () => { openConversation = null; clearTimeout(timer); $('thread').hidden = true; $('conv-list').hidden = false; void loadConversations(); });
$('composer').addEventListener('submit', async (event) => {
  event.preventDefault();
  const input = $('composer-input'); const content = input.value.trim();
  if (!content || openConversation === null) return;
  input.value = '';
  await guard(() => postMessage(state.baseUrl, state.key, openConversation, content));
  void loadMessages();
});
api.storage.onChanged.addListener((_changes, area) => { if (area === 'local') void render(); });
void render();

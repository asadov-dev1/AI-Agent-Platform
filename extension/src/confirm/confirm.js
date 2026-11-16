import { api } from '../lib/browser.js';
import { redact, totalRedactions } from '../lib/redact.js';

const id = new URLSearchParams(location.search).get('id');
const store = api.storage.session ?? api.storage.local;
const $ = (n) => document.getElementById(n);
const TITLES = { summarize: 'Summarize', explain: 'Explain', research: 'Research', save_memory: 'Save to memory', send_project: 'Send to project' };

function fail(text) { $('error').textContent = text; $('error').hidden = false; }

const pending = (await store.get(`pending:${id}`))[`pending:${id}`];
if (!pending) {
  fail('This request has expired. Start it again from the page.');
  $('approve').disabled = true;
} else {
  $('title').textContent = TITLES[pending.action] ?? 'Confirm';
  $('where').textContent = `${pending.page.title || pending.host} — ${pending.host}`;
  const sel = redact(pending.content.selection);
  const body = redact(pending.content.pageContent);
  const parts = [];
  if (sel.text) parts.push(`Selected text:\n${sel.text}`);
  if (body.text) parts.push(`Page content:\n${body.text}`);
  $('preview').value = parts.join('\n\n');
  const removed = totalRedactions(sel.counts) + totalRedactions(body.counts);
  if (removed) { $('redactions').textContent = `${removed} sensitive item(s) were removed.`; $('redactions').hidden = false; }
  if (pending.action === 'send_project') {
    $('project-row').hidden = false;
    for (const p of pending.projects ?? []) {
      const option = document.createElement('option');
      option.value = String(p.id);
      option.textContent = p.name;
      $('project').append(option);
    }
    if (!pending.projects?.length) { fail('You have no projects to send to.'); $('approve').disabled = true; }
  }
  if (pending.content.pageContent) { $('remember-row').hidden = false; $('remember-host').textContent = pending.host; }
}

$('approve').addEventListener('click', async () => {
  $('approve').disabled = true;
  const projectId = pending.action === 'send_project' ? Number($('project').value) : null;
  const reply = await api.runtime.sendMessage({ type: 'confirm', id, instruction: $('instruction').value, projectId, remember: $('remember').checked });
  if (reply?.ok) window.close();
  else { fail(reply?.error ?? 'The action failed'); $('approve').disabled = false; }
});
$('cancel').addEventListener('click', async () => { await api.runtime.sendMessage({ type: 'cancel', id }); window.close(); });

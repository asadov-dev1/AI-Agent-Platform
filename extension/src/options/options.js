import { api } from '../lib/browser.js';
import { PlatformError, deleteConnection, getStatus, normalizeBaseUrl, originPermissionPattern, pollPairing, startPairing } from '../lib/platform-api.js';
import { clearConnection, isConnected, load, save } from '../lib/storage.js';

const $ = (n) => document.getElementById(n);
const say = (text, cls = '') => { $('status').textContent = text; $('status').className = cls; };
const manifest = api.runtime.getManifest();
const browserName = api.runtime.getURL('').startsWith('moz-extension') ? 'firefox' : 'chrome';
let cancelled = false;

async function render() {
  const s = await load();
  const connected = isConnected(s);
  $('connect').hidden = connected; $('manage').hidden = !connected;
  if (s.baseUrl) $('base-url').value = s.baseUrl;
  if (!connected) return;
  $('manage-link').href = `${s.baseUrl}/extension`;
  const p = s.permissions;
  $('summary').textContent = `Connected to ${s.baseUrl}. Actions: ${p?.actions?.join(', ') || 'none'}. Page content: ${p?.page_content ? 'allowed (with a preview each time unless you chose always)' : 'not allowed'}.`;
  const list = $('always'); list.replaceChildren();
  const hosts = Object.keys(s.domainConsent ?? {});
  if (!hosts.length) { const li = document.createElement('li'); li.className = 'muted'; li.textContent = 'None.'; list.append(li); }
  for (const host of hosts) {
    const li = document.createElement('li'); li.className = 'row';
    const name = document.createElement('span'); name.textContent = host;
    const b = document.createElement('button'); b.textContent = 'Remove';
    b.addEventListener('click', async () => { const { [host]: _gone, ...rest } = (await load()).domainConsent; await save({ domainConsent: rest }); void render(); });
    li.append(name, b); list.append(li);
  }
}

async function requestOriginAccess(origin) {
  // Least privilege: host access is requested only for the one platform origin the user typed.
  const granted = await api.permissions.request({ origins: [originPermissionPattern(origin, browserName)] });
  if (!granted) throw new PlatformError('Access to the platform address was not granted.', 0, 'permission');
}

$('connect-btn').addEventListener('click', async () => {
  cancelled = false;
  try {
    const origin = normalizeBaseUrl($('base-url').value);
    await requestOriginAccess(origin);
    const started = await startPairing(origin, browserName, `${browserName} extension`, manifest.version);
    $('user-code').textContent = started.user_code;
    $('approve-link').href = `${origin}${started.verification_path}?code=${encodeURIComponent(started.user_code)}`;
    $('pairing').hidden = false; say('Waiting for your approval in the platform…');
    const deadline = Date.now() + started.expires_in * 1000;
    while (!cancelled && Date.now() < deadline) {
      await new Promise((r) => setTimeout(r, started.interval * 1000));
      if (cancelled) break;
      const result = await pollPairing(origin, started.device_code);
      if (result.status === 'approved') {
        await save({ baseUrl: origin, key: result.key, connectionId: result.connection_id, browser: browserName, permissions: result.permissions, lastResult: null });
        const status = await getStatus(origin, result.key);
        await save({ serverRules: status.domain_rules, projects: status.projects });
        $('pairing').hidden = true; say('Connected.', 'ok'); void render(); return;
      }
      if (result.status === 'denied') { say('The request was denied in the platform.', 'error'); $('pairing').hidden = true; return; }
      if (result.status === 'expired') break;
    }
    $('pairing').hidden = true;
    say(cancelled ? 'Cancelled.' : 'The code expired. Try again.', 'error');
  } catch (error) {
    $('pairing').hidden = true;
    say(error instanceof PlatformError ? error.message : 'Could not connect.', 'error');
  }
});
$('cancel-pairing').addEventListener('click', () => { cancelled = true; });
$('disconnect').addEventListener('click', async () => {
  const s = await load();
  try { await deleteConnection(s.baseUrl, s.key); say('Disconnected and revoked.', 'ok'); } catch (error) {
    // 401 = already revoked; anything else: forget locally and tell the user to revoke in the platform.
    say(error instanceof PlatformError && error.status === 401 ? 'The connection was already revoked.' : 'Forgot the key on this browser. Revoke the connection in the platform if the server could not be reached.', 'error');
  }
  await clearConnection(); await save({ domainConsent: {} }); void render();
});
void render();

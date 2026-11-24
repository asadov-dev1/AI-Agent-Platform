// Drives the desktop app's renderer over CDP and exercises the native credential bridge.
//   node scripts/desktop_secure_store_cdp.mjs <cdp-port> <marker-token>
// Prints RESULT lines; exit 0 only if the bridge answered every call.
const [port, token] = process.argv.slice(2);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let target;
for (let i = 0; i < 80 && !target; i++) {
  try { target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.type === 'page' && t.url.startsWith('http://127.0.0.1')); } catch {}
  if (!target) await sleep(500);
}
if (!target) { console.log('RESULT no page target'); process.exit(2); }
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((r) => ws.addEventListener('open', r));
let id = 0; const pending = new Map();
ws.addEventListener('message', (e) => { const m = JSON.parse(e.data); if (pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } });
const send = (method, params = {}) => new Promise((r) => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const ev = async (expr) => { const r = (await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true })).result; return r.exceptionDetails ? { error: r.exceptionDetails.exception?.description ?? 'exception' } : r.result.value; };
const KEY = 'ai_agent_platform_refresh_token';
console.log('RESULT bridge-kind', JSON.stringify(await ev('window.aiAgentNative && [window.aiAgentNative.kind, window.aiAgentNative.platform]')));
console.log('RESULT bridge-keys', JSON.stringify(await ev('Object.keys(window.aiAgentNative).sort()')));
console.log('RESULT set', JSON.stringify(await ev(`window.aiAgentNative.secureSet(${JSON.stringify(KEY)}, ${JSON.stringify(token)}).then(() => 'resolved', (e) => 'rejected: ' + e.message)`)));
console.log('RESULT get-after-set', JSON.stringify(await ev(`window.aiAgentNative.secureGet(${JSON.stringify(KEY)})`)));
console.log('RESULT bad-key', JSON.stringify(await ev(`window.aiAgentNative.secureGet('../../x').then(() => 'resolved', () => 'rejected')`)));
console.log('RESULT remove', JSON.stringify(await ev(`window.aiAgentNative.secureRemove(${JSON.stringify(KEY)}).then(() => 'resolved', (e) => 'rejected: ' + e.message)`)));
console.log('RESULT localStorage-has-token', JSON.stringify(await ev(`JSON.stringify({...localStorage}).includes(${JSON.stringify(token)})`)));
ws.close();

// Drive the desktop app's renderer over CDP: load the https origin, sign in, confirm /chat.
import fs from 'node:fs';
const [port, credFile] = process.argv.slice(2);
const [user, pass] = fs.readFileSync(credFile, 'utf8').trim().split('\n');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let target;
// 90 s allows for a cold Electron/Xvfb start on a busy hosted runner.
for (let i = 0; i < 180 && !target; i++) {
  try { target = (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).find((t) => t.type === 'page'); } catch {}
  if (!target) await sleep(500);
}
if (!target) { console.log('RESULT no page target'); process.exit(2); }
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((r) => ws.addEventListener('open', r));
let id = 0; const pending = new Map();
ws.addEventListener('message', (e) => { const m = JSON.parse(e.data); if (pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); } });
const send = (method, params = {}) => new Promise((r) => { const i = ++id; pending.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const ev = async (expr) => (await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true })).result?.result?.value;
const waitFor = async (expr, ms = 20000) => { for (let t = 0; t < ms; t += 250) { if (await ev(expr)) return true; await sleep(250); } return false; };
console.log('initial url', await ev('location.href'));
await sleep(2000);
if (!['/login','/chat'].includes(await ev('location.pathname'))) await ev(`location.href='https://app.test:8443/login'`);
await sleep(1000);
await waitFor(`location.href.startsWith('https://app.test:8443')`);
if (!(await waitFor(`location.pathname==='/chat'||!!document.getElementById('username')`))) { console.log('RESULT login form not found at', await ev('location.href'), await ev('document.title')); process.exit(3); }
if (await ev(`location.pathname==='/chat'`)) { console.log('RESULT already signed in (session restored) at', await ev('location.href')); process.exit(0); }
const setv = (sel, v) => `(()=>{const el=document.getElementById(${JSON.stringify(sel)});const s=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;s.call(el,${JSON.stringify(v)});el.dispatchEvent(new Event('input',{bubbles:true}));return true})()`;
await ev(setv('username', user)); await ev(setv('password', pass));
await ev(`document.querySelector('form button[type=submit]').click()`);
const ok = await waitFor(`location.pathname==='/chat'`);
await sleep(3000);
console.log(ok && (await ev(`location.pathname`)) === '/chat' ? 'RESULT signed in, stable at ' + (await ev('location.href')) : 'RESULT sign-in failed at ' + (await ev('location.href')) + ' error=' + (await ev(`document.querySelector('[role=alert]')?.textContent`)));
ws.close();

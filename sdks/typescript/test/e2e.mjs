// Run by tests/integration/test_ts_sdk_e2e.py against a live server (not part of `npm test`).
import { Client, PermissionDeniedError, AuthenticationError } from "../dist/index.js";

const { BASE_URL, FULL_KEY, NARROW_KEY } = process.env;
const c = new Client({ apiKey: FULL_KEY, baseUrl: BASE_URL, maxRetries: 0 });
const out = {};
out.me = await c.me();
const conv = await c.conversations.create("from ts");
out.listed = (await c.conversations.list()).map((x) => x.id);
out.convId = conv.id;
const goal = await c.goals.create({ title: "TS goal", importance: 2 });
out.paused = (await c.goals.action(goal.id, "pause")).status;
out.agents = (await c.agents.list()).length;
const narrow = new Client({ apiKey: NARROW_KEY, baseUrl: BASE_URL, maxRetries: 0 });
await narrow.agents.list();
out.narrowDenied = await narrow.conversations.list().then(() => false, (e) => e instanceof PermissionDeniedError);
out.badKey = await new Client({ apiKey: "aap_bad_key", baseUrl: BASE_URL, maxRetries: 0 }).me().then(() => false, (e) => e instanceof AuthenticationError);
console.log(JSON.stringify(out));

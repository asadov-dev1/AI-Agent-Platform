// Test support for tests/unit/test_sdk_request_parity.py (not a node:test file).
//
//   node test/contract-recorder.mjs calls            -> the HTTP request every SDK method sends
//   node test/contract-recorder.mjs errors < cases   -> the SDK error each HTTP failure becomes
//
// The case names and arguments mirror CASES in the Python test; the Python test
// asserts both SDKs send identical requests and that each request is valid
// against the OpenAPI document. Output is JSON on stdout.
import { STATUS_CODES } from "node:http";
import { Client } from "../dist/index.js";

const mode = process.argv[2];

async function describe(init) {
  const url = new URL(init.url);
  const query = {};
  for (const [k, v] of url.searchParams) query[k] = v;
  const rec = {
    method: init.method,
    path: url.pathname,
    query,
    idempotency_key: init.headers["Idempotency-Key"] ?? null,
    json: null,
    form: null,
  };
  if (typeof init.body === "string") rec.json = JSON.parse(init.body);
  else if (init.body instanceof FormData) {
    rec.form = [];
    for (const [name, value] of init.body) rec.form.push([name, value.name ?? null, value.type ?? null]);
  }
  return rec;
}

function recordingClient(sink) {
  const fetchStub = async (input, init) => {
    sink.push(await describe({ url: String(input), method: init.method, headers: init.headers, body: init.body }));
    if (init.method === "DELETE") return new Response(null, { status: 204 });
    if (String(input).endsWith("/content")) return new Response(new Uint8Array([1, 2, 3]));
    if (String(input).includes("/messages/stream")) {
      return new Response("event: stream_ready\ndata: {}\n\n", { headers: { "content-type": "text/event-stream" } });
    }
    return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
  };
  return new Client({ apiKey: "k_test", baseUrl: "http://sdk.test", maxRetries: 0, fetch: fetchStub });
}

const KEY = "idem_key_0123456789";
const FILE = new Uint8Array([104, 105]);

// Same names as CASES in tests/unit/test_sdk_request_parity.py.
const CASES = {
  "me": (c) => c.me(),
  "catalog.models": (c) => c.catalog.models(),
  "catalog.tools": (c) => c.catalog.tools(),
  "agents.list": (c) => c.agents.list(),
  "conversations.create.min": (c) => c.conversations.create(),
  "conversations.create.max": (c) => c.conversations.create("T", { projectId: 7 }),
  "conversations.list.min": (c) => c.conversations.list(),
  "conversations.list.max": (c) => c.conversations.list({ beforeId: 9, limit: 20, projectId: 7 }),
  "conversations.messages.min": (c) => c.conversations.messages(3),
  "conversations.messages.max": (c) => c.conversations.messages(3, { afterId: 4, limit: 10 }),
  "conversations.send.min": (c) => c.conversations.send(3, "hi"),
  "conversations.send.max": (c) => c.conversations.send(3, "hi", { model: "m/x", agentId: "general", fileIds: [5, 6], idempotencyKey: KEY }),
  "conversations.stream": async (c) => { for await (const _ of c.conversations.stream(3, { cursor: "1:2" })) { /* drain */ } },
  "executions.list.min": (c) => c.executions.list(),
  "executions.list.max": (c) => c.executions.list({ conversationId: 3, beforeId: 9, limit: 20 }),
  "executions.get": (c) => c.executions.get(4),
  "executions.events.min": (c) => c.executions.events(4),
  "executions.events.max": (c) => c.executions.events(4, { afterSequence: 2, limit: 50 }),
  "executions.cancel": (c) => c.executions.cancel(4),
  "workflows.list.min": (c) => c.workflows.list(),
  "workflows.list.max": (c) => c.workflows.list({ beforeId: 9, limit: 20 }),
  "workflows.get": (c) => c.workflows.get(2),
  "workflows.run.min": (c) => c.workflows.run(2),
  "workflows.run.max": (c) => c.workflows.run(2, "go", { idempotencyKey: KEY }),
  "workflows.get_run": (c) => c.workflows.getRun(8),
  "workflows.list_runs.min": (c) => c.workflows.listRuns(),
  "workflows.list_runs.max": (c) => c.workflows.listRuns({ workflowId: 2, trigger: "goal", beforeId: 9, limit: 20 }),
  "workflows.cancel_run": (c) => c.workflows.cancelRun(8),
  "workflows.run_goal.min": (c) => c.workflows.runGoal("write a summary of the report"),
  "workflows.run_goal.max": (c) => c.workflows.runGoal("write a summary of the report", {
    projectId: 3, budget: { max_tokens: 5000, max_duration_seconds: 60, max_revisions: 1, max_cost_usd: 1.5 },
    requirePlanApproval: true, criticModel: "m/critic", verifyOutput: false, idempotencyKey: KEY,
  }),
  "goals.list.min": (c) => c.goals.list(),
  "goals.list.max": (c) => c.goals.list({ beforeId: 9, limit: 20 }),
  "goals.get": (c) => c.goals.get(6),
  "goals.create.min": (c) => c.goals.create({ title: "Ship it" }),
  "goals.create.max": (c) => c.goals.create({
    title: "Ship it", description: "d", run_prompt: "do the thing now", importance: 4,
    deadline_at: "2027-01-01T00:00:00Z", interval_minutes: 60, milestones: [{ title: "m1", done: false }],
  }),
  "goals.action.pause": (c) => c.goals.action(6, "pause"),
  "goals.action.resume": (c) => c.goals.action(6, "resume"),
  "goals.action.cancel": (c) => c.goals.action(6, "cancel"),
  "files.list.min": (c) => c.files.list(3),
  "files.list.max": (c) => c.files.list(3, { beforeId: 9, limit: 20 }),
  "files.upload.min": (c) => c.files.upload(3, FILE, "a.txt"),
  "files.upload.max": (c) => c.files.upload(3, FILE, "a.txt", { contentType: "text/plain", idempotencyKey: KEY }),
  "files.get": (c) => c.files.get(5),
  "files.text": (c) => c.files.text(5),
  "files.download": (c) => c.files.download(5),
  "files.delete": (c) => c.files.delete(5),
  "usage.summary": (c) => c.usage.summary(),
  "usage.quota": (c) => c.usage.quota(),
};

async function runCalls() {
  const out = {};
  for (const [name, fn] of Object.entries(CASES)) {
    const sink = [];
    await fn(recordingClient(sink));
    if (sink.length !== 1) throw new Error(`${name}: expected 1 request, saw ${sink.length}`);
    out[name] = sink[0];
  }
  return out;
}

async function runErrors() {
  const chunks = [];
  for await (const chunk of process.stdin) chunks.push(chunk);
  const cases = JSON.parse(Buffer.concat(chunks).toString("utf8"));
  const out = [];
  for (const { status, body, headers } of cases) {
    // An HTTP/1.1 server sends a reason phrase (Python's httpx derives it from the code for any
    // protocol); over HTTP/2 fetch's statusText is empty and the TypeScript SDK says "Request failed".
    const fetchStub = async () => new Response(body === "" ? null : body, { status, statusText: STATUS_CODES[status] ?? "", headers });
    const c = new Client({ apiKey: "k", baseUrl: "http://sdk.test", maxRetries: 0, fetch: fetchStub });
    try {
      await c.me();
      out.push({ error: null });
    } catch (e) {
      out.push({ name: e.constructor.name, status: e.status, code: e.code, message: e.message, retryAfter: e.retryAfter, requestId: e.requestId });
    }
  }
  return out;
}

const result = mode === "calls" ? await runCalls() : mode === "errors" ? await runErrors() : null;
if (result === null) { console.error("usage: contract-recorder.mjs calls|errors"); process.exit(2); }
process.stdout.write(JSON.stringify(result));

import test from "node:test";
import assert from "node:assert/strict";
import {
  Client, AuthenticationError, PermissionDeniedError, RateLimitError, ServerError, ConnectionFailed,
  verifySignature, constructEvent, computeSignature, WebhookVerificationError,
} from "../dist/index.js";

const json = (status, body, headers = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });
const make = (fetch, extra = {}) => new Client({ apiKey: "aap_test", baseUrl: "http://api.test", fetch, maxRetries: 0, ...extra });

test("sends bearer key and drops undefined params", async () => {
  let seen;
  const c = make(async (url, init) => { seen = { url, auth: init.headers.Authorization }; return json(200, []); });
  await c.conversations.list({ limit: 3 });
  assert.equal(seen.auth, "Bearer aap_test");
  assert.equal(new URL(seen.url).search, "?limit=3");
});

test("requires an api key", () => assert.throws(() => new Client({ apiKey: "" })));

test("maps errors to typed exceptions", async () => {
  for (const [status, cls] of [[401, AuthenticationError], [403, PermissionDeniedError], [429, RateLimitError], [500, ServerError]]) {
    const c = make(async () => json(status, { error: "code_x", message: "boom" }, { "x-request-id": "rid", "retry-after": "2" }));
    await assert.rejects(c.agents.list(), (e) => e instanceof cls && e.code === "code_x" && e.message.includes("boom") && e.requestId === "rid");
  }
});

test("retries 429 after Retry-After, never replays POST on 5xx", async () => {
  let calls = 0;
  const c = make(async () => (++calls === 1 ? json(429, { error: "rate_limited", message: "slow" }, { "retry-after": "0.01" }) : json(200, [])), { maxRetries: 2 });
  assert.deepEqual(await c.agents.list(), []);
  assert.equal(calls, 2);
  let posts = 0;
  const c2 = make(async () => { posts++; return json(503, { error: "x", message: "down" }); }, { maxRetries: 2 });
  await assert.rejects(c2.conversations.create("t"), ServerError);
  assert.equal(posts, 1);
});

test("network failure becomes ConnectionFailed", async () => {
  await assert.rejects(make(async () => { throw new TypeError("refused"); }).agents.list(), ConnectionFailed);
});

test("send/wait polls the reply", async () => {
  let polls = 0;
  const c = make(async (url, init) => {
    if (init.method === "POST") {
      assert.deepEqual(JSON.parse(init.body), { content: "hi", preferred_agent_id: "coder" });
      return json(202, { id: 7, role: "assistant", content: "", status: "pending" });
    }
    assert.equal(new URL(url).searchParams.get("after_id"), "6");
    return json(200, [{ id: 7, role: "assistant", content: "done", status: ++polls > 1 ? "completed" : "pending" }]);
  });
  const reply = await c.conversations.chat(1, "hi", { agentId: "coder", pollMs: 1 });
  assert.equal(reply.content, "done");
});

test("parses SSE streams including chunk splits and comments", async () => {
  const text = ": keepalive\n\nid: 1:1\nevent: stream_ready\ndata: {\"ok\": true}\n\nevent: message_update\ndata: {\"id\": 7, \"status\": \"completed\"}\n\n";
  const enc = new TextEncoder();
  const stream = new ReadableStream({ start(ctl) { ctl.enqueue(enc.encode(text.slice(0, 30))); ctl.enqueue(enc.encode(text.slice(30))); ctl.close(); } });
  let url;
  const c = make(async (u, init) => { url = u; assert.equal(init.headers.Accept, "text/event-stream"); return new Response(stream, { headers: { "content-type": "text/event-stream" } }); });
  const events = [];
  for await (const e of c.conversations.stream(1, { cursor: "3:4" })) events.push(e);
  assert.equal(new URL(url).searchParams.get("cursor"), "3:4");
  assert.deepEqual(events.map((e) => e.event), ["stream_ready", "message_update"]);
  assert.equal(events[0].id, "1:1");
  assert.equal(events[1].data.status, "completed");
});

test("stream error status throws typed error", async () => {
  const c = make(async () => json(403, { error: "authorization_error", message: "no" }));
  await assert.rejects(async () => { for await (const _ of c.conversations.stream(1)) { /* */ } }, PermissionDeniedError);
});

test("upload sends multipart with idempotency key", async () => {
  let seen;
  const c = make(async (url, init) => {
    seen = { key: init.headers["Idempotency-Key"], isForm: init.body instanceof FormData, name: init.body.get("file").name };
    return json(201, { id: 3, filename: "a.txt" });
  });
  await c.files.upload(1, new TextEncoder().encode("hello"), "a.txt", { idempotencyKey: "k".repeat(20) });
  assert.deepEqual(seen, { key: "k".repeat(20), isForm: true, name: "a.txt" });
});

test("webhook verification, including a signature produced by the backend", async () => {
  const body = '{"id":"evt_1","type":"goal.run"}';
  const backendHeader = "t=1700000000,v1=0344d07c0d7d689edcf7cc5d2f63575a59d979fc1cd4e6a8d004887b6faccbcd";
  assert.equal(await verifySignature("whsec_vector", backendHeader, body, { now: 1700000100 }), true);
  assert.equal(await verifySignature("whsec_vector", backendHeader, body + " ", { now: 1700000100 }), false);
  assert.equal(await verifySignature("other", backendHeader, body, { now: 1700000100 }), false);
  assert.equal(await verifySignature("whsec_vector", backendHeader, body, { now: 1700009999 }), false); // stale
  assert.equal(await verifySignature("whsec_vector", "garbage", body), false);
  const now = Math.floor(Date.now() / 1000);
  const header = `t=${now},v1=${await computeSignature("s", now, body)}`;
  assert.equal((await constructEvent("s", header, body)).id, "evt_1");
  await assert.rejects(constructEvent("s", header, body + "x"), WebhookVerificationError);
});

test("forwards Idempotency-Key on send, workflow run and goal run (parity with the Python SDK)", async () => {
  const seen = [];
  const fetchImpl = async (url, init) => {
    seen.push([init.method, new URL(url).pathname, init.headers["Idempotency-Key"] ?? null]);
    return new Response(JSON.stringify({ id: 1, status: "pending" }), { status: 202, headers: { "Content-Type": "application/json" } });
  };
  const c = new Client({ apiKey: "k", baseUrl: "http://x", fetch: fetchImpl });
  await c.conversations.send(5, "hi", { idempotencyKey: "abcdefghijklmnop" });
  await c.workflows.run(2, "go", { idempotencyKey: "run-key-0000000001" });
  await c.workflows.runGoal("ship", { idempotencyKey: "goal-key-000000001" });
  await c.conversations.send(5, "no key");
  assert.deepEqual(seen, [
    ["POST", "/api/v1/conversations/5/messages", "abcdefghijklmnop"],
    ["POST", "/api/v1/workflows/2/runs", "run-key-0000000001"],
    ["POST", "/api/v1/workflow-runs/goal", "goal-key-000000001"],
    ["POST", "/api/v1/conversations/5/messages", null],
  ]);
});

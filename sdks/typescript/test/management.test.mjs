import test from "node:test";
import assert from "node:assert/strict";
import { ManagementClient, ConflictError, NotFoundError } from "../dist/index.js";

const json = (status, body) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

test("logs in, then lists, resolves and reconciles tool operations with typed errors", async () => {
  const seen = [];
  const c = new ManagementClient({
    baseUrl: "http://api.test/",
    fetch: async (url, init) => {
      const u = new URL(url);
      seen.push({ path: u.pathname, search: u.search, init });
      if (u.pathname === "/api/v1/auth/login") return json(200, { access_token: "tok", refresh_token: "r" });
      if (u.pathname === "/api/v1/tool-operations") return json(200, [{ id: 7, status: "uncertain", reconcilable: true }]);
      if (u.pathname.endsWith("/resolve")) return json(200, { id: 7, status: "completed", resolution_kind: "owner_confirmed", decisions: [{ verified: false }] });
      if (u.pathname.endsWith("/reconcile")) return json(409, { error: "conflict", message: "already resolved" });
      return json(404, { error: "not_found", message: "Operation not found" });
    },
  });
  await c.login("owner", "pw");
  const listed = await c.toolOperations.list({ status: "uncertain" });
  assert.equal(listed[0].id, 7);
  assert.equal(seen[1].init.headers.Authorization, "Bearer tok");
  assert.equal(seen[1].search, "?status=uncertain");
  const done = await c.toolOperations.resolve(7, "confirmed_applied", { note: "seen", idempotencyKey: "k".repeat(20) });
  assert.equal(done.resolution_kind, "owner_confirmed");
  assert.equal(seen[2].init.headers["Idempotency-Key"], "k".repeat(20));
  assert.deepEqual(JSON.parse(seen[2].init.body), { outcome: "confirmed_applied", note: "seen" });
  await assert.rejects(c.toolOperations.reconcile(7), (e) => e instanceof ConflictError && e.message.includes("already"));
  assert.equal(seen[3].init.headers["Idempotency-Key"], undefined);
  await assert.rejects(c.toolOperations.get(99), NotFoundError);
});
